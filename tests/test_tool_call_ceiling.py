from unittest import TestCase
from agent_engine.contracts import LIMITS, TASK_LIMITS, AGENT_CREATE, AGENT_UPDATE, REQUEST_CREATE, validate
from agent_engine.errors import EngineError


class ToolCallCeilingTests(TestCase):
    def test_limits(self):
        for count in (1, 20, 50, 100):
            limits = dict(max_tool_calls=count, max_output_tokens=2000,
                          max_duration_seconds=300, max_corrections=0)
            validate(LIMITS, limits)
            validate(TASK_LIMITS, {'max_tool_calls': count})
            validate(REQUEST_CREATE, {'objective': 'Test', 'limits': limits})
            agent = dict(name='Test', instructions='Test', timezone='UTC',
                         capabilities=['openai.analysis'], limits=limits)
            validate(AGENT_CREATE, agent)
            validate(AGENT_UPDATE, dict(agent, expected_revision=1))

    def test_invalid_limits(self):
        for count in (0, 101, 1.5):
            with self.assertRaises(EngineError):
                validate(TASK_LIMITS, {'max_tool_calls': count})
            with self.assertRaises(EngineError):
                validate(LIMITS, dict(max_tool_calls=count, max_output_tokens=2000,
                                      max_duration_seconds=300, max_corrections=0))
