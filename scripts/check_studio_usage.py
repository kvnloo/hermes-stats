"""Offline smoke probe. Reads paths named by the caller; prints only aggregate model metadata."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from _load import load  # type: ignore[import-not-found]

load()
from hermes_stats import stats_api, stats_server  # type: ignore[import-not-found]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', required=True, type=Path)
    parser.add_argument('--traces', required=True, type=Path)
    parser.add_argument('--as-of', required=True, help='ISO timestamp with explicit UTC offset')
    args = parser.parse_args()
    stamp = datetime.fromisoformat(args.as_of)
    if stamp.tzinfo is None:
        parser.error('--as-of needs a timezone')
    now = int(stamp.timestamp() * 1000)
    state = stats_server.Source(args.home, args.traces, voice_location='studio').current()
    path = '/api/stats/model-dashboard'
    print('as-of', args.as_of, 'profiles read:', len(state.hermes.profiles), 'voice calls read:', len(state.voice.calls))
    for name in ('1h', '24h', '7d', 'all'):
        query = f'range={name}'
        report = stats_api.route(path, query, state.hermes, state.voice, now)
        stats_server._dumps(report)
        window = stats_api.window(name, now)
        by_source = Counter(e.source for e in state.voice.usage if window.has(e.at))
        overview = stats_api.route('/api/stats/overview', query, state.hermes, state.voice, now)
        native = overview['overall']['totalRequests']
        total = sum(r['requests'] for r in report['byModel'])
        assert total == native + sum(by_source.values())
        assert total == sum(p['requests'] for p in report['modelSeries']) == sum(p['requests'] for p in report['modelPerformanceSeries'])
        voice_only = [r for r in report['byModel'] if r['source'] in ('z0live', 'z0live-lane')]
        assert all(r['tokens'] is None and r['cost'] is None and r['location'] == 'studio' for r in voice_only)
        print(json.dumps({'range':name, 'native':native, 'voice':by_source, 'total':total,
                          'voice_rows': [{k:r[k] for k in ('model','requests','failures','p50Ms','p90Ms')} for r in voice_only]
                          if name == 'all' else len(voice_only)}))
        if name == 'all':
            assert by_source['z0live'] > 0 and by_source['z0live-lane'] > 0


if __name__ == '__main__':
    main()
