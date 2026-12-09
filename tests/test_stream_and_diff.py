import io, json, os, sys, tempfile, unittest, urllib.error
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lisicode


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def sse(*chunks):
    out = b''
    for c in chunks:
        out += b'data: ' + (c if isinstance(c, bytes) else json.dumps(c).encode()) + b'\n\n'
    return FakeResp(out + b'data: [DONE]\n\n')


class StreamTests(unittest.TestCase):
    def test_text_stream(self):
        resp = sse({'choices': [{'delta': {'content': 'При'}}]}, {'choices': [{'delta': {'content': 'вет'}}]},
                   {'choices': [], 'usage': {'total_tokens': 7}})
        with mock.patch('urllib.request.urlopen', return_value=resp):
            r = lisicode.api_stream('k', {'model': 'm', 'messages': []})
        self.assertEqual(r['choices'][0]['message']['content'], 'Привет')
        self.assertEqual(r['usage']['total_tokens'], 7)
        self.assertTrue(r['_streamed'])

    def test_tool_call_assembled_from_chunks(self):
        resp = sse({'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'c1', 'function': {'name': 'read_file', 'arguments': '{"pa'}}]}}]},
                    {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': 'th":"a.py"}'}}]}}]})
        with mock.patch('urllib.request.urlopen', return_value=resp):
            r = lisicode.api_stream('k', {})
        tc = r['choices'][0]['message']['tool_calls'][0]
        self.assertEqual(tc['id'], 'c1')
        self.assertEqual(tc['function']['name'], 'read_file')
        self.assertEqual(json.loads(tc['function']['arguments']), {'path': 'a.py'})

    def test_gemini_style_calls_without_index(self):
        resp = sse({'choices': [{'delta': {'tool_calls': [{'id': '', 'function': {'name': 'list_files', 'arguments': '{}'}}]}}]},
                    {'choices': [{'delta': {'tool_calls': [{'id': '', 'function': {'name': 'read_file', 'arguments': '{"path":"x"}'}}]}}]})
        with mock.patch('urllib.request.urlopen', return_value=resp):
            r = lisicode.api_stream('k', {})
        tcs = r['choices'][0]['message']['tool_calls']
        self.assertEqual([t['function']['name'] for t in tcs], ['list_files', 'read_file'])
        self.assertTrue(all(t['id'] for t in tcs))

    def test_fallback_when_stream_rejected(self):
        err = urllib.error.HTTPError('u', 400, 'bad', {}, io.BytesIO(b'no stream'))
        with mock.patch('urllib.request.urlopen', side_effect=err), \
             mock.patch.object(lisicode, 'api_call', return_value={'choices': [{'message': {'content': 'ok'}}]}) as ac:
            r = lisicode.chat_request('k', {'model': 'm'})
        ac.assert_called_once()
        self.assertFalse(r['_streamed'])


class DiffAndInstructionTests(unittest.TestCase):
    def test_overwrite_shows_diff(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d).resolve(); (w / 'a.txt').write_text('one\ntwo\n', encoding='utf-8')
            buf = io.StringIO()
            with mock.patch.object(lisicode, 'confirm_action', return_value=True), mock.patch('sys.stdout', buf):
                lisicode.write_file(w, 'a.txt', 'one\nthree\n')
            out = buf.getvalue()
            self.assertIn('+three', out); self.assertIn('-two', out)
            self.assertEqual((w / 'a.txt').read_text(encoding='utf-8'), 'one\nthree\n')

    def test_overwrite_declined_keeps_file(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d).resolve(); (w / 'a.txt').write_text('old', encoding='utf-8')
            with mock.patch.object(lisicode, 'confirm_action', return_value=False), mock.patch('sys.stdout', io.StringIO()):
                self.assertEqual(lisicode.write_file(w, 'a.txt', 'new'), 'Перезапись отменена')
            self.assertEqual((w / 'a.txt').read_text(encoding='utf-8'), 'old')

    def test_new_file_preview(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d).resolve(); buf = io.StringIO()
            with mock.patch('sys.stdout', buf): lisicode.write_file(w, 'sub/n.txt', 'x\ny\n')
            self.assertIn('Новый файл', buf.getvalue()); self.assertTrue((w / 'sub' / 'n.txt').exists())

    def test_instructions_file(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d)
            self.assertEqual(lisicode.instructions_block(w), '')
            (w / 'LISICODE.md').write_text('Всегда отвечай кратко', encoding='utf-8')
            self.assertIn('Всегда отвечай кратко', lisicode.instructions_block(w))


class ProviderTests(unittest.TestCase):
    def tearDown(self): lisicode.set_provider('target')

    def test_gemini_models_prefix_and_filter(self):
        lisicode.set_provider('gemini')
        data = {'data': [{'id': 'models/gemini-2.5-flash'}, {'id': 'models/text-embedding-004'}]}
        with mock.patch.object(lisicode, 'api_call', return_value=data):
            self.assertEqual(lisicode.models_list('k'), ['gemini-2.5-flash'])

    def test_provider_urls(self):
        lisicode.set_provider('groq'); self.assertEqual(lisicode.API, 'https://api.groq.com/openai/v1')
        lisicode.set_provider('openrouter'); self.assertEqual(lisicode.API, 'https://openrouter.ai/api/v1')

    def test_old_config_key_migrates_to_target(self):
        cfg = {'api_key': 'sk-old-key-123456'}
        with mock.patch('builtins.input', return_value=''):
            self.assertEqual(lisicode.get_key(cfg), 'sk-old-key-123456')
        self.assertEqual(cfg['api_keys']['target'], 'sk-old-key-123456')
        self.assertEqual(lisicode.CURRENT_PROVIDER, 'target')


class KeyDetectionTests(unittest.TestCase):
    def test_target_models_fixed_list_without_network(self):
        lisicode.set_provider('target')
        with mock.patch.object(lisicode, 'api_call', side_effect=AssertionError('no network')):
            ms = lisicode.models_list('k')
        self.assertEqual(ms[0], 'claude-opus-5-5'); self.assertIn('gemini-4-argon', ms); self.assertEqual(len(ms), 21)

    def tearDown(self): lisicode.set_provider('target')

    def test_detect_provider_by_prefix(self):
        d = lisicode.detect_provider
        self.assertEqual(d('gkabc123'), 'target')
        self.assertEqual(d('gk-abc123'), 'target')
        self.assertEqual(d('gsk_abc'), 'groq')   # gsk_ — это Groq, не Target Shop
        self.assertIsNone(d('JKabc123'))
        self.assertEqual(d('sk-ant-api03-xyz'), 'anthropic')
        self.assertEqual(d('sk-or-v1-xyz'), 'openrouter')
        self.assertEqual(d('gsk_abc'), 'groq')
        self.assertEqual(d('xai-abc'), 'xai')
        self.assertEqual(d('AIzaSyABC'), 'gemini')
        self.assertEqual(d('sk-proj-abc'), 'openai')
        self.assertIsNone(d('something-else'))

    def test_new_gk_key_selects_target_and_saves(self):
        cfg = {}
        with mock.patch.object(lisicode, 'read_secret', return_value='gktest1234567'), \
             mock.patch.object(lisicode, 'api_call', return_value={'data': []}), \
             mock.patch.object(lisicode, 'save_cfg'), mock.patch('sys.stdout', io.StringIO()):
            k = lisicode.get_key(cfg)
        self.assertEqual(k, 'gktest1234567')
        self.assertEqual(cfg['provider'], 'target')
        self.assertEqual(cfg['api_keys']['target'], 'gktest1234567')
        self.assertEqual(lisicode.API, 'https://api.target-app.shop/v1')

    def test_openai_key_switches_url_and_unknown_key_asks(self):
        cfg = {}
        with mock.patch.object(lisicode, 'read_secret', return_value='sk-proj-abcdef123456'), \
             mock.patch.object(lisicode, 'api_call', return_value={'data': []}), \
             mock.patch.object(lisicode, 'save_cfg'), mock.patch('sys.stdout', io.StringIO()):
            lisicode.get_key(cfg)
        self.assertEqual(cfg['provider'], 'openai'); self.assertEqual(lisicode.API, 'https://api.openai.com/v1')
        cfg2 = {}
        with mock.patch.object(lisicode, 'read_secret', return_value='weirdkey123456'), \
             mock.patch('builtins.input', return_value='3'), \
             mock.patch.object(lisicode, 'api_call', return_value={'data': []}), \
             mock.patch.object(lisicode, 'save_cfg'), mock.patch('sys.stdout', io.StringIO()):
            lisicode.get_key(cfg2)
        self.assertEqual(cfg2['provider'], 'groq')

    def test_rejected_key_restores_previous_provider(self):
        lisicode.set_provider('target')
        with mock.patch.object(lisicode, 'read_secret', return_value='gsk_badkey123456'), \
             mock.patch.object(lisicode, 'api_call', side_effect=RuntimeError('HTTP 401: nope')), \
             mock.patch('sys.stdout', io.StringIO()):
            with self.assertRaises(RuntimeError): lisicode.get_key({})
        self.assertEqual(lisicode.CURRENT_PROVIDER, 'target')

    def test_models_endpoint_missing_is_only_warning(self):
        with mock.patch.object(lisicode, 'api_call', side_effect=RuntimeError('HTTP 404: no models')), mock.patch('sys.stdout', io.StringIO()):
            lisicode.verify_key('sk-ant-x')   # не должно падать

    def test_manual_model_when_list_unavailable(self):
        with mock.patch.object(lisicode, 'models_list', side_effect=RuntimeError('HTTP 404')), \
             mock.patch('builtins.input', return_value='claude-sonnet-5-5'), mock.patch('sys.stdout', io.StringIO()):
            self.assertEqual(lisicode.choose_model({}, 'k'), 'claude-sonnet-5-5')

    def test_manual_model_name_instead_of_number(self):
        with mock.patch.object(lisicode, 'models_list', return_value=['a', 'b']), \
             mock.patch('builtins.input', return_value='my-model-x'), mock.patch('sys.stdout', io.StringIO()):
            self.assertEqual(lisicode.choose_model({}, 'k'), 'my-model-x')

    def test_large_list_search_then_pick(self):
        ms = ['gpt-%d' % i for i in range(60)] + ['claude-x', 'claude-y']
        answers = iter(['claude', '2'])
        with mock.patch.object(lisicode, 'models_list', return_value=ms), \
             mock.patch('builtins.input', lambda *_: next(answers)), mock.patch('sys.stdout', io.StringIO()):
            self.assertEqual(lisicode.choose_model({}, 'k'), 'claude-y')


class ConfirmEnterTests(unittest.TestCase):
    def tearDown(self):
        lisicode.APPROVAL_QUEUE = None

    def _answer(self, text):
        import queue
        q = queue.Queue(); q.put(text); lisicode.APPROVAL_QUEUE = q
        with mock.patch('sys.stdout', io.StringIO()):
            return lisicode.confirm_action('test')

    def test_enter_rejects_and_returns(self):
        with mock.patch.object(lisicode, 'AUTO_MODE', False):
            self.assertFalse(self._answer(''))

    def test_y_and_n(self):
        with mock.patch.object(lisicode, 'AUTO_MODE', False):
            self.assertTrue(self._answer('y'))
            self.assertFalse(self._answer('n'))


class AgentSpawnTests(unittest.TestCase):
    def _msg_call(self, name, args):
        return {'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'c1', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}}]}}], '_streamed': False}

    def _msg_text(self, t):
        return {'choices': [{'message': {'role': 'assistant', 'content': t}}], '_streamed': True}

    def test_top_agent_hires_helper_and_gets_result(self):
        import tempfile
        responses = [self._msg_call('spawn_agent', {'name': 'Кодер', 'role': 'Пишешь код', 'task': 'hello', 'can_spawn': False}),
                     self._msg_text('код готов'), self._msg_text('итог')]
        offered = []
        def fake(key, payload):
            offered.append([t['function']['name'] for t in payload.get('tools', []) if 'function' in t])
            return responses.pop(0)
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(lisicode, 'chat_request', side_effect=fake), \
             mock.patch.object(lisicode, 'log_chat'), mock.patch.object(lisicode, 'log_api_message'), \
             mock.patch.object(lisicode, 'web_emit'), mock.patch.object(lisicode, 'status'), \
             mock.patch.object(lisicode, 'load_project_memory', return_value={}), mock.patch('sys.stdout', io.StringIO()):
            lisicode.AGENT_COUNT[0] = 0
            top = lisicode.Agent('k', 'm', Path(d).resolve()); top.name = 'План'; top.role = 'Планы'; top.can_spawn = True
            top.ask('задача')
        self.assertEqual(top.last_answer, 'итог')
        self.assertEqual(lisicode.AGENT_COUNT[0], 1)
        self.assertIn('spawn_agent', offered[0])
        self.assertNotIn('spawn_agent', offered[1])   # помощник без права нанимать

    def test_depth_limit_blocks_spawning(self):
        a = lisicode.Agent('k', 'm', Path('.'))
        a.can_spawn = True; a.depth = lisicode.MAX_AGENT_DEPTH
        self.assertNotIn('spawn_agent', [t['function']['name'] for t in a.tools() if 'function' in t])
        self.assertIn('Нет права', a.spawn({'name': 'x', 'role': 'y', 'task': 'z'}))

    def test_count_limit(self):
        a = lisicode.Agent('k', 'm', Path('.')); a.can_spawn = True
        lisicode.AGENT_COUNT[0] = lisicode.MAX_AGENTS_PER_RUN
        try:
            self.assertIn('лимит', a.spawn({'name': 'x', 'role': 'y', 'task': 'z'}))
        finally:
            lisicode.AGENT_COUNT[0] = 0

class RobustnessTests(unittest.TestCase):
    def test_repair_dangling_tool_call(self):
        hist = [{'role': 'user', 'content': 'a'},
                {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'x1', 'type': 'function', 'function': {'name': 'f', 'arguments': '{}'}}]},
                {'role': 'user', 'content': 'b'}]
        out = lisicode.repair_messages(hist)
        self.assertEqual([m['role'] for m in out], ['user', 'assistant', 'tool', 'user'])
        self.assertEqual(out[2]['tool_call_id'], 'x1')

    def test_repair_drops_orphan_tool_message(self):
        out = lisicode.repair_messages([{'role': 'user', 'content': 'a'}, {'role': 'tool', 'tool_call_id': 'zz', 'content': 'old'}])
        self.assertEqual([m['role'] for m in out], ['user'])

    def test_big_history_is_compacted_and_keeps_last_user(self):
        hist = []
        for i in range(40):
            hist.append({'role': 'user', 'content': 'task %d' % i})
            hist.append({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'c%d' % i, 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}}]})
            hist.append({'role': 'tool', 'tool_call_id': 'c%d' % i, 'content': 'x' * 15000})
        hist.append({'role': 'user', 'content': 'ПОСЛЕДНЯЯ ЗАДАЧА'})
        out = lisicode.prepare_messages(hist, budget=200000)
        self.assertLessEqual(lisicode.msgs_size(out), 200000 + 20000)
        self.assertEqual(out[0]['role'], 'user')
        self.assertEqual(out[-1]['content'], 'ПОСЛЕДНЯЯ ЗАДАЧА')
        ids = {c['id'] for m in out if m.get('tool_calls') for c in m['tool_calls']}
        self.assertTrue(all(m['tool_call_id'] in ids for m in out if m.get('role') == 'tool'))

    def test_small_history_untouched(self):
        hist = [{'role': 'user', 'content': 'hi'}, {'role': 'assistant', 'content': 'yo'}]
        self.assertEqual(lisicode.prepare_messages(hist), hist)

    def test_partial_stream_then_timeout_keeps_text(self):
        class Boom(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def __iter__(self):
                yield b'data: ' + json.dumps({'choices': [{'delta': {'content': 'Начало ответа'}}]}).encode() + b'\n'
                raise TimeoutError('timed out')
        with mock.patch('urllib.request.urlopen', return_value=Boom()), mock.patch('sys.stdout', io.StringIO()):
            r = lisicode.api_stream('k', {})
        msg = r['choices'][0]['message']
        self.assertIn('Начало ответа', msg['content']); self.assertIn('оборвалось', msg['content'])
        self.assertNotIn('tool_calls', msg)

    def test_timeout_without_data_gives_clear_error(self):
        with mock.patch('urllib.request.urlopen', side_effect=TimeoutError('timed out')), mock.patch('sys.stdout', io.StringIO()):
            with self.assertRaises(RuntimeError) as cm: lisicode.api_stream('k', {})
        self.assertIn('не отвечал', str(cm.exception))

    def test_network_errors_are_retried(self):
        ok = {'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}], '_streamed': False}
        with mock.patch.object(lisicode, 'api_stream', side_effect=[RuntimeError('Сеть/API: x'), RuntimeError('Сеть/API: y'), ok]) as st, \
             mock.patch.object(lisicode, 'status'), mock.patch('time.sleep'):
            self.assertEqual(lisicode.chat_request('k', {}), ok)
        self.assertEqual(st.call_count, 3)

    def test_other_errors_not_retried(self):
        with mock.patch.object(lisicode, 'api_stream', side_effect=RuntimeError('HTTP 400: bad')) as st:
            with self.assertRaises(RuntimeError): lisicode.chat_request('k', {})
        self.assertEqual(st.call_count, 1)

    def test_ask_sends_repaired_history(self):
        import tempfile
        sent = []
        def fake(key, payload):
            sent.append(payload['messages']); return {'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}], '_streamed': True}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(lisicode, 'chat_request', side_effect=fake), \
             mock.patch.object(lisicode, 'log_chat'), mock.patch.object(lisicode, 'log_api_message'), mock.patch.object(lisicode, 'web_emit'), \
             mock.patch.object(lisicode, 'status'), mock.patch.object(lisicode, 'load_project_memory', return_value={}), mock.patch('sys.stdout', io.StringIO()):
            a = lisicode.Agent('k', 'm', Path(d).resolve())
            a.history = [{'role': 'user', 'content': 'старое'},
                         {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'dang', 'type': 'function', 'function': {'name': 'run_command', 'arguments': '{}'}}]}]
            a.ask('продолжи')
        roles = [m['role'] for m in sent[0]]
        self.assertEqual(roles, ['system', 'user', 'assistant', 'tool', 'user'])

class TruncationTests(unittest.TestCase):
    def test_eof_without_done_marks_incomplete(self):
        body = b'data: ' + json.dumps({'choices': [{'delta': {'content': 'Обрезано'}}]}).encode() + b'\n\n'
        with mock.patch('urllib.request.urlopen', return_value=FakeResp(body)), mock.patch('sys.stdout', io.StringIO()):
            r = lisicode.api_stream('k', {})
        self.assertIn('неполный', r['choices'][0]['message']['content'])

    def test_finish_reason_without_done_is_complete(self):
        body = (b'data: ' + json.dumps({'choices': [{'delta': {'content': 'Целый ответ'}}]}).encode() + b'\n\n' +
                b'data: ' + json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]}).encode() + b'\n\n')
        with mock.patch('urllib.request.urlopen', return_value=FakeResp(body)), mock.patch('sys.stdout', io.StringIO()):
            r = lisicode.api_stream('k', {})
        self.assertEqual(r['choices'][0]['message']['content'], 'Целый ответ')

    def test_truncated_tool_call_is_dropped(self):
        body = b'data: ' + json.dumps({'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'c', 'function': {'name': 'write_file', 'arguments': '{"path":"a.py","con'}}]}}]}).encode() + b'\n\n'
        with mock.patch('urllib.request.urlopen', return_value=FakeResp(body)), mock.patch('sys.stdout', io.StringIO()):
            r = lisicode.api_stream('k', {})
        self.assertNotIn('tool_calls', r['choices'][0]['message'])

if __name__ == '__main__':
    unittest.main()
