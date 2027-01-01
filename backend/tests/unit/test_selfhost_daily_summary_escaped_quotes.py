"""selfhost: a valid daily-summary JSON whose text quotes something is kept, not the fallback.

Upstream's repair step un-escaped every \\" before parsing, so valid JSON with a quoted word in the overview failed
("Expecting ',' delimiter") and the day got the 30-character fallback. Reuses the generator fixture of
test_daily_summary_zero_coordinate_locations.
"""

import json
from datetime import datetime, timezone

from tests.unit.test_daily_summary_zero_coordinate_locations import _configure, _Convo, ext  # noqa: F401


def _summary_for(ext, llm_text):
    _configure(ext)
    ext.get_llm.return_value.invoke.return_value.content = llm_text
    convo = _Convo('c1', started_at=datetime(2026, 6, 29, 14, 0, tzinfo=timezone.utc))
    return ext.generate_comprehensive_daily_summary('uid', [convo], '2026-06-29')


def test_escaped_quote_in_overview_is_kept(ext):
    payload = {
        'headline': 'A busy Thursday',
        'overview': 'You met the "new" lender and planned the open house.',
        'day_emoji': 'x',
        'highlights': [],
    }
    result = _summary_for(ext, json.dumps(payload, indent=2))
    assert result['headline'] == 'A busy Thursday'
    assert result['overview'] == 'You met the "new" lender and planned the open house.'


def test_double_escaped_values_are_still_repaired(ext):
    # The shape upstream's repair exists for: a value wrapped in \"...\" instead of "...".
    result = _summary_for(ext, '{"headline": \\"Quiet day\\", "overview": "Mostly errands.", "day_emoji": "x"}')
    assert result['headline'] == 'Quiet day'
    assert result['overview'] == 'Mostly errands.'
