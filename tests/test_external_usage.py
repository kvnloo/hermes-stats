import json
import os
import tempfile
import unittest
from pathlib import Path

from test_stats_adapter import NOW, SECRET, _store
from hermes_stats import stats_hermes, stats_narrate, stats_server  # type: ignore[import-not-found]

PATH = '/api/stats/model-dashboard'


class ExternalUsageTest(unittest.TestCase):
    def test_studio_voice_reads_only_countable_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            trace = home / 'voice/2026-11-28/101010-call1.jsonl'
            trace.parent.mkdir(parents=True)
            def row(t, ev, **fields):
                return dict(t=t, wall=NOW-60+t, ev=ev, **fields)
            def turn(t, role, id):
                return row(t, 'rx', src='provider', type='turn.done', event={'turn': {'role': role, 'id': id, 'transcript': SECRET}})
            rows = [row(0, 'call.created', engine='gpt-live', model='gpt-live-1-codex'),
                    turn(1, 'user', 'u'), turn(2, 'assistant', 'a'), turn(3, 'assistant', 'a'),
                    row(4, 'rx', src='provider', type='session.usage.updated', event={'usage': {'audio_duration_ms': 100}}),
                    row(5, 'delegation.start', did='d', request=SECRET),
                    row(6, 'lanes.tier', did='d', tier='fast', s=0.8, model='m-fast', errors={'m-bad': SECRET, 'm-skip': 'SKIP'}),
                    row(7, 'delegation.done', did='d', answer=SECRET)]
            trace.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            (trace.parent/'101010-call1-copy.jsonl').symlink_to(trace)
            duplicate = trace.parent.with_name('2026-11-29')/trace.name
            duplicate.parent.mkdir()
            duplicate.write_bytes(trace.read_bytes())
            app = stats_server.App(stats_server.Source(home, home/'voice'), None, stats_narrate.Cache(None))
            status, payload = stats_server.get_api(app, PATH, 'range=all')
            self.assertEqual(status, 200)
            by = {r['model']: r for r in payload['byModel']}
            self.assertEqual(set(by), {'gpt-live-1-codex', 'm-fast', 'm-bad', 'm-skip'})
            self.assertEqual(by['gpt-live-1-codex']['requests'], 1)
            self.assertIsNone(by['gpt-live-1-codex']['failures'])
            self.assertEqual(by['m-fast']['p90Ms'], 800)
            self.assertEqual(by['m-bad']['failures'], 1)
            self.assertEqual(by['m-skip']['failures'], 0)
            self.assertTrue(all(r['cost'] is None and r['tokens'] is None for r in by.values()))
            self.assertNotIn(SECRET, json.dumps(payload))
            self.assertEqual(stats_server.get_api(app, '/api/stats/overview', 'range=all')[1]['overall']['totalRequests'], 0)

    def test_unknown_provider_only_dedups_exact_unique_window_and_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/'state.db'
            counts = (1, 100, 20, 0, 0, 0, 0.1, None, NOW-55, NOW-50)
            _store(p, [('s','cli','m','remote',None,NOW-60,None,None)], [], [
                ('s','m','remote','aux',*counts), ('s','m','', 'aux',*counts),
                ('s','m','unknown','aux',*counts[:-2],NOW-40,NOW-35),
                ('s','n','remote','aux',*counts), ('s','n','other','aux',*counts), ('s','n','unknown','aux',*counts),
                ('s','p','remote','aux',*counts), ('s','p','unknown','aux',1, 99,*counts[2:]),
                ('s','q','remote','aux',*counts[:-2],None,None), ('s','q','unknown','aux',*counts[:-2],None,None)])
            data = stats_hermes.load([('p',p)], now=NOW)
            self.assertEqual(len(data.calls), 9)
            self.assertEqual([(c.provider,c.at) for c in data.calls if c.model=='m'],
                             [('remote',(NOW-50)*1000),('unknown',(NOW-35)*1000)])
            self.assertTrue(any('duplicate' in n for n in data.notices))

    def test_ingress_replay_conflict_window_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ingress = home/'usage'
            ingress.mkdir()
            base = dict(version=1, source='jev', id='evt-1', timestampMs=(NOW-10)*1000, model='local-7b',
                        provider=None, location='studio', localInference=True, tokens=12, durationMs=10, failed=False)
            def write(name, rows):
                (ingress/name).write_text(''.join(json.dumps(r)+'\n' for r in rows))
            write('a.jsonl', [base, dict(base,id='old',timestampMs=(NOW-86401)*1000),
                              dict(base,id='conflict'), dict(base,id='wrong',version=True),
                              dict(base,id='remote',model='remote',localInference=False,cost=0),
                              dict(base,id='unsafe', model=SECRET, text=SECRET), dict(base,id='native',source='hermes')])
            write('b.jsonl', [dict(base,provider='ollama'), dict(base,id='conflict',tokens=999),
                              dict(base,id='other',source='other',tokens=5,durationMs=None)])
            outside = home/'outside.jsonl'
            outside.write_text(json.dumps(dict(base,id='not-imported'))+'\n')
            (ingress/'link.jsonl').symlink_to(outside)
            os.mkfifo(ingress/'fifo.jsonl')
            app = stats_server.App(stats_server.Source(home, home/'none', ingress), None, stats_narrate.Cache(None))
            status, payload = stats_server.get_api(app, PATH, 'range=24h')
            self.assertEqual(status, 200)
            self.assertNotIn(SECRET, json.dumps(payload))
            self.assertTrue(payload['notices'])
            by = {r['provider']:r for r in payload['byModel'] if r['model']=='local-7b'}
            self.assertEqual((by['ollama']['requests'],by['ollama']['tokens'],by['ollama']['p50Ms'],by['ollama']['cost']), (1,12,10,0))
            self.assertEqual((by['unknown']['source'],by['unknown']['location']), ('other','studio'))
            self.assertIsNone(next(r for r in payload['byModel'] if r['model']=='remote')['cost'])
            self.assertEqual(sum(r['requests'] for r in payload['modelSeries']), 3)
            self.assertEqual(sum(r['requests'] for r in stats_server.get_api(app, PATH, 'range=all')[1]['byModel']), 4)
            write('c.jsonl', [dict(base,id='new')])
            self.assertEqual(sum(r['requests'] for r in stats_server.get_api(app, PATH, 'range=24h')[1]['byModel']), 4)
            snapshot = stats_server.snapshot_api(app.source.current(), NOW*1000)
            self.assertEqual(sum(r['requests'] for r in snapshot[PATH+'?range=24h']['byModel']), 4)

            symlink_root = home/'symlink-root'
            symlink_root.symlink_to(ingress)
            alternate = stats_server.App(stats_server.Source(home, home/'none', symlink_root), None, stats_narrate.Cache(None))
            self.assertEqual(stats_server.get_api(alternate, PATH, 'range=all')[1]['byModel'], [])
