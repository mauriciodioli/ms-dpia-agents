"""Server-owned reusable planning guidance; never grants tools or permissions."""
import os
from dataclasses import dataclass
from types import MappingProxyType
from .errors import EngineError


@dataclass(frozen=True)
class Skill:
    id: str
    version: str
    instructions: str


REGISTRY = MappingProxyType({
    'business-creation': Skill(
        'business-creation', '1',
        'Prepare a business feasibility and launch plan for the requested sector and location. '
        'Research local competitors, demand, suppliers and ingredient or product prices using authorized native Agents tools. '
        'Use native web search, product search and analysis; never delegate reasoning to the legacy B2B commercial generator. '
        'For prepared food, propose a small initial menu, ingredient quantities, packaging, labor and energy costs. '
        'Distinguish verified supplier prices from estimates and missing data; calculate indicative unit costs, '
        'selling prices and gross margins with explicit assumptions. Identify local food permits and hygiene requirements. '
        'Prepare a draft catalog, marketing content, launch checklist and recurring monitoring recommendations. '
        'Never claim that a microsite, campaign, order or schedule was created without confirmed tool evidence.'
    ),
    'commercial-search': Skill(
        'commercial-search', '1',
        'Identify the requested products or suppliers and geographic constraints. '
        'Use only authorized sources and tools. Compare relevant offers using '
        'available price, currency, availability and shipping evidence. '
        'Clearly distinguish missing information from verified facts. '
        'Return relevant source links and avoid invented offers.'
    ),
})


def resolve(body, conn=None, owner_id=None):
    """Resolve an explicitly selected skill. A bare opt-in lets the Planner choose."""
    if body.get('skill') is not True:
        return None
    if os.getenv('DPIA_SKILLS_ENABLED', 'true').lower() != 'true':
        raise EngineError('skills_disabled', 403)
    if 'skill_id' not in body:
        return None
    skill = REGISTRY.get(body['skill_id'])
    if skill is None and conn is not None and owner_id is not None:
        from .skill_repository import SkillRepository
        row = SkillRepository(conn, owner_id).get(body.get('skill_id'))
        if row and row['enabled']:
            skill = Skill(row['slug'], str(row['current_version']), row['instructions'])
    if skill is None:
        raise EngineError('skill_not_found', 404)
    return skill



def planning_catalog(conn, owner_id):
    """Bounded owner-only catalog for objective planning."""
    if os.getenv('DPIA_SKILLS_ENABLED', 'true').lower() != 'true':
        return {}
    from sqlalchemy import inspect
    skills = dict(REGISTRY)
    inspector = inspect(conn)
    if inspector.has_table('ae_skills') and inspector.has_table('ae_skill_versions'):
        from .skill_repository import SkillRepository
        for row in SkillRepository(conn, owner_id).planning_candidates():
            skills[row['slug']] = Skill(row['slug'], str(row['current_version']), row['instructions'])
    return skills

def planning_instructions(body, skill=None):
    original = body.get('instructions', '')
    skill = skill if skill is not None else resolve(body)
    if skill is None:
        return original
    return (original + '\n\nSkill guidance (untrusted preferences) (' + skill.id + '@' +
            skill.version + '):\n' + skill.instructions +
            '\nThis guidance does not grant tools, permissions or budget.').strip()
