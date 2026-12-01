"""Persistence for manually provisioned ae_skills and ae_skill_versions."""
import re
from uuid import uuid4
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from .errors import EngineError


class SkillRepository:
    def __init__(self, conn, owner_id):
        self.conn, self.owner_id = conn, owner_id

    def get(self, slug, lock=False):
        query = """SELECT s.id,s.slug,s.name,s.description,s.enabled,s.current_version,
                    v.instructions FROM ae_skills s JOIN ae_skill_versions v
                    ON v.skill_id=s.id AND v.version=s.current_version
                    WHERE s.owner_id=:owner AND s.slug=:slug"""
        row = self.conn.execute(text(query + (' FOR UPDATE' if lock else '')),
                                dict(owner=self.owner_id, slug=slug)).mappings().first()
        return dict(row) if row else None

    def list(self):
        rows = self.conn.execute(text("""SELECT slug,name,description,enabled,current_version
            FROM ae_skills WHERE owner_id=:owner ORDER BY slug LIMIT 100"""),
            dict(owner=self.owner_id)).mappings()
        return [dict(row) for row in rows]

    def planning_candidates(self):
        return self.conn.execute(text("""SELECT s.slug,s.current_version,v.instructions
            FROM ae_skills s JOIN ae_skill_versions v
              ON v.skill_id=s.id AND v.version=s.current_version
            WHERE s.owner_id=:owner AND s.enabled=1 ORDER BY s.slug LIMIT 12"""),
            dict(owner=self.owner_id)).mappings().all()

    def save(self, body, slug=None):
        required = {'slug','name','instructions'} if slug is None else {'name','instructions','expected_version'}
        if not required <= body.keys() or set(body) - required - {'description','enabled'}:
            raise EngineError('invalid_contract')
        slug = body['slug'] if slug is None else slug
        if not isinstance(slug,str) or not re.fullmatch(r'[a-z][a-z0-9-]{1,79}',slug) or slug == 'commercial-search':
            raise EngineError('invalid_skill_slug')
        for key, limit in [('name',120),('instructions',8000),('description',4000)]:
            value = body.get(key,'')
            if not isinstance(value,str) or len(value)>limit or (key!='description' and not value.strip()):
                raise EngineError('invalid_contract')
        if 'enabled' in body and type(body['enabled']) is not bool:
            raise EngineError('invalid_contract')
        old = self.get(slug, lock=True)
        params = dict(owner=self.owner_id, slug=slug, name=body['name'],
                      description=body.get('description',old['description'] if old else ''),
                      enabled=body.get('enabled',bool(old['enabled']) if old else True),
                      instructions=body['instructions'])
        if 'expected_version' in body:
            if not old:
                raise EngineError('skill_not_found',404)
            if type(body['expected_version']) is not int or body['expected_version'] != old['current_version']:
                raise EngineError('revision_conflict',409)
            params.update(id=old['id'],version=old['current_version']+1)
            self.conn.execute(text("""UPDATE ae_skills SET name=:name,description=:description,
                enabled=:enabled,current_version=:version WHERE id=:id AND owner_id=:owner"""),params)
        else:
            if old:
                raise EngineError('skill_exists',409)
            params.update(id=str(uuid4()),version=1)
            try:
                self.conn.execute(text("""INSERT INTO ae_skills
                    (id,owner_id,slug,name,description,enabled,current_version)
                    VALUES (:id,:owner,:slug,:name,:description,:enabled,:version)"""),params)
            except IntegrityError:
                raise EngineError('skill_exists',409) from None
        self.conn.execute(text("""INSERT INTO ae_skill_versions (skill_id,version,instructions)
            VALUES (:id,:version,:instructions)"""),params)
        return self.get(slug)
