"""Public HeyGen looks may carry ``status: null``; they must stay selectable."""
import pytest
from agent_engine.errors import EngineError
from agent_engine.heygen_resources import resolve_resource, resources

LOOK = {'id': 'look_1', 'name': 'Ana', 'avatar_type': 'studio_avatar', 'supported_api_engines': ['avatar_v', 'avatar_iv']}


def provider(look):
    def request(path, params=None):
        if path == '/v3/avatars/looks':
            return {'data': [look], 'has_more': False}
        if path.startswith('/v3/avatars/looks/'):
            return {'data': look}
        if path == '/v3/models/audio/voices':
            return {'data': [{'voice_id': 'voice_1', 'name': 'Voz', 'language': 'es'}], 'has_more': False}
        return {'data': {'capabilities': [{'language': 'es', 'locale': None, 'engines': [
            {'engine': 'heygen_voice', 'models': ['heygen-voice-1']}]}]}}
    return request


@pytest.mark.parametrize('extra', [{}, {'status': None}, {'status': 'completed'}])
def test_ready_look_is_listed_and_selected(extra):
    request = provider({**LOOK, **extra})
    result = resources(request, 'es')
    assert [a['id'] for a in result['avatars']] == ['look_1']
    assert 'VIDEO_AVATAR_UNAVAILABLE' not in result['errors']
    assert 'avatars_reviewed' not in result
    assert resolve_resource(request, 'avatar_id', '', 'es')[0] == 'look_1'
    assert resolve_resource(request, 'avatar_id', 'look_1', 'es')[0] == 'look_1'


@pytest.mark.parametrize('extra', [
    {'status': 'processing'}, {'status': 'pending_consent'}, {'status': 'failed'},
    {'supported_api_engines': ['heygen-avatar-6']}, {'supported_api_engines': None}])
def test_unusable_look_is_never_offered(extra):
    request = provider({**LOOK, **extra})
    result = resources(request, 'es')
    assert result['avatars'] == []
    assert 'VIDEO_AVATAR_UNAVAILABLE' in result['errors']
    with pytest.raises(EngineError, match='VIDEO_AVATAR_UNAVAILABLE'):
        resolve_resource(request, 'avatar_id', '', 'es')


def test_empty_list_says_what_was_reviewed():
    result = resources(provider({**LOOK, 'status': None, 'supported_api_engines': ['heygen-avatar-6']}), 'es')
    # The same look answers the public and the private query.
    assert result['avatars_reviewed'] == {'total': 2, 'engines': {'heygen-avatar-6': 2}, 'status': {'none': 2}}
