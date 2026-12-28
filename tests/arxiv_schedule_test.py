"""arXiv's announcement calendar, and the Research banner built from it.

2026-12-28: arXiv held Sunday night's batch for its December 25 holiday. Every
fetch worked and returned nothing, and the day published as "Partial collection"
under a banner saying Monday carries the weekend's papers. It does not: Monday
carries Thursday 2 PM to Friday 2 PM ET, and the weekend lands in Tuesday's
report. Submission dates below were read from arXiv's own OAI records.

  python3 -m unittest tests.arxiv_schedule_test -v
"""
import json
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from generators import arxiv_schedule as sched
from generators.json_generator import JSONGenerator, get_arxiv_notice

HOLIDAY_STATUS = {'status': 'success', 'count': 24, 'error': None, 'expected_gap': 'arxiv_holiday'}


class HolidayCalendarTests(unittest.TestCase):
    def test_reports_that_really_had_no_batch_after_a_holiday(self):
        """Each of these published with 0 arXiv papers."""
        for report, holiday in {
            '2026-01-02': date(2026, 1, 1),    # Thursday holiday -> Friday report
            '2026-01-20': date(2026, 1, 19),   # Monday holiday -> Tuesday report
            '2026-06-22': date(2026, 6, 19),   # Friday holiday -> Monday report
            '2026-07-06': date(2026, 7, 3),
            '2026-09-08': date(2026, 9, 7),
            '2026-10-13': date(2026, 10, 12),
            '2026-11-12': date(2026, 11, 11),
            '2026-12-28': date(2026, 12, 25),
            '2027-01-04': date(2027, 1, 1),
        }.items():
            with self.subTest(report=report):
                self.assertEqual(sched.holiday_before(report), holiday)

    def test_ordinary_and_weekend_reports_have_no_holiday(self):
        for report in ('2026-12-21', '2026-12-25', '2026-12-26', '2026-12-27', '2026-12-29', '2026-06-29'):
            with self.subTest(report=report):
                self.assertIsNone(sched.holiday_before(report))

    def test_years_without_a_published_calendar_are_reported_as_unknown(self):
        self.assertTrue(sched.calendar_covers('2027-12-31'))
        self.assertFalse(sched.calendar_covers('2028-01-03'))


class SubmissionWindowTests(unittest.TestCase):
    def test_normal_windows(self):
        for report, start, end in (
            ('2026-12-14', datetime(2026, 12, 10, 14), datetime(2026, 12, 11, 14)),  # Mon: Thu-Fri
            ('2026-12-15', datetime(2026, 12, 11, 14), datetime(2026, 12, 14, 14)),  # Tue: Fri-Mon
            ('2026-12-16', datetime(2026, 12, 14, 14), datetime(2026, 12, 15, 14)),  # Wed: Mon-Tue
        ):
            with self.subTest(report=report):
                self.assertEqual(sched.submission_window(report), (start, end))

    def test_window_reaches_back_over_a_held_batch(self):
        for report, start, end in (
            ('2026-12-29', datetime(2026, 12, 24, 14), datetime(2026, 12, 28, 14)),
            ('2026-10-14', datetime(2026, 10, 9, 14), datetime(2026, 10, 13, 14)),
            ('2026-11-13', datetime(2026, 11, 10, 14), datetime(2026, 11, 12, 14)),
        ):
            with self.subTest(report=report):
                self.assertEqual(sched.submission_window(report, previous_held=True), (start, end))


class NoticeTests(unittest.TestCase):
    def test_monday_is_thursday_to_friday_not_the_weekend(self):
        n = get_arxiv_notice('2026-12-21', arxiv_count=700)
        self.assertEqual(n['title'], 'Monday Edition')
        self.assertIn('between Thursday and Friday at 2 PM ET', n['message'])
        self.assertIn("weekend arrive in Tuesday's report", n['message'])

    def test_tuesday_carries_the_weekend(self):
        n = get_arxiv_notice('2026-12-22', arxiv_count=1535)
        self.assertEqual(n['title'], 'Tuesday Edition')
        self.assertIn('between Friday and Monday at 2 PM ET', n['message'])
        self.assertIn('weekend', n['message'])
        self.assertIn('largest', n['message'])

    def test_weekend_points_at_monday_and_tuesday(self):
        for day in ('2026-12-19', '2026-12-20'):
            n = get_arxiv_notice(day, arxiv_count=0)
            self.assertEqual(n['title'], 'Weekend Edition')
            self.assertIn("next batch arrives in Monday's report", n['message'])
            self.assertIn("weekend arrive in Tuesday's", n['message'])

    def test_weekend_before_a_held_monday(self):
        n = get_arxiv_notice('2026-12-27', arxiv_count=0)
        self.assertIn('December 25 holiday', n['message'])
        self.assertIn("Tuesday's report", n['message'])
        self.assertNotIn("Monday's report", n['message'])

    def test_weekend_and_monday_before_a_monday_holiday(self):
        """Labor Day: Monday's report is normal, Tuesday's is empty."""
        for day, count in (('2026-09-06', 0), ('2026-09-07', 500)):
            n = get_arxiv_notice(day, arxiv_count=count)
            self.assertIn("Wednesday's report", n['message'])
            self.assertIn('September 7 holiday', n['message'])
            self.assertNotIn("Tuesday's", n['message'])

    def test_holiday_notice_replaces_the_weekday_one(self):
        n = get_arxiv_notice('2026-12-28', arxiv_count=0, holiday_gap=True)
        self.assertEqual((n['type'], n['title']), ('info', 'arXiv Holiday'))
        self.assertIn('December 25 holiday', n['message'])
        self.assertIn("Tuesday's report", n['message'])

    def test_first_batch_after_a_holiday_gives_its_real_range(self):
        n = get_arxiv_notice('2026-12-29', arxiv_count=900, previous_held=True)
        self.assertEqual(n['title'], 'Post-Holiday Edition')
        self.assertIn('Thursday, December 24 and Monday, December 28 at 2 PM ET', n['message'])
        self.assertIn('December 25 holiday', n['message'])

    def test_a_weekday_with_no_papers_never_describes_todays_papers(self):
        """An outage must not sit under "Today's arXiv papers were..."."""
        for day in ('2026-12-21', '2026-12-22', '2026-12-28'):
            self.assertIsNone(get_arxiv_notice(day, arxiv_count=0))

    def test_ordinary_midweek_and_bad_dates_have_no_notice(self):
        for day in ('2026-12-16', '2026-12-17', '2026-12-18', 'nonsense'):
            self.assertIsNone(get_arxiv_notice(day, arxiv_count=700))


class PublishedFilesTests(unittest.TestCase):
    def _publish(self, web, day, papers, research_status):
        items = [{'id': f'p{i}', 'title': 't', 'source_type': 'arxiv',
                  'url': f'http://arxiv.org/abs/{i}'} for i in range(papers)]
        items.append({'id': 'lw', 'title': 'post', 'source_type': 'research_blog', 'url': 'https://lw.example'})
        date_dir = Path(web) / 'data' / day
        date_dir.mkdir(parents=True, exist_ok=True)
        gen = JSONGenerator(web)
        result = {'date': day, 'collection_status': {'research': research_status},
                  'category_reports': {'research': {'all_items': items, 'top_items': []}}}
        gen._generate_summary_json(str(date_dir), result)
        gen._generate_category_files(str(date_dir), result)
        return (json.loads((date_dir / 'summary.json').read_text()),
                json.loads((date_dir / 'research.json').read_text()))

    def test_holiday_then_the_day_after(self):
        with TemporaryDirectory() as web:
            summary, research = self._publish(web, '2026-12-28', 0, dict(HOLIDAY_STATUS))
            row = next(s for s in summary['collection_status']['sources'] if s['name'] == 'research')
            self.assertEqual(row['status'], 'success')
            self.assertEqual(row['expected_gap'], 'arxiv_holiday')
            self.assertEqual(summary['collection_status']['warnings'], [])
            self.assertEqual(research['notice']['title'], 'arXiv Holiday')

            _, after = self._publish(web, '2026-12-29', 3, {'status': 'success', 'count': 4, 'error': None})
            self.assertEqual(after['notice']['title'], 'Post-Holiday Edition')

    def test_a_holiday_arxiv_ignored_is_not_called_held(self):
        """Thanksgiving 2026 was on the calendar and 321 papers arrived anyway."""
        with TemporaryDirectory() as web:
            ok = {'status': 'success', 'count': 4, 'error': None}
            self._publish(web, '2026-11-27', 3, dict(ok))
            _, monday = self._publish(web, '2026-11-30', 3, dict(ok))
            self.assertEqual(monday['notice']['title'], 'Monday Edition')

    def test_unreachable_feeds_are_published_without_changing_the_status(self):
        with TemporaryDirectory() as web:
            note = "Couldn't reach 2 of 18 research feeds: nature.com (2 feeds)."
            summary, research = self._publish(
                web, '2026-12-16', 3, {'status': 'success', 'count': 4, 'error': None, 'notes': [note]})
            row = next(s for s in summary['collection_status']['sources'] if s['name'] == 'research')
            self.assertEqual((row['status'], row['notes']), ('success', [note]))
            self.assertEqual(research['source_notes'], [note])
            self.assertNotIn('notice', research)

    def test_a_clean_day_adds_no_new_fields(self):
        with TemporaryDirectory() as web:
            summary, research = self._publish(web, '2026-12-16', 3, {'status': 'success', 'count': 4, 'error': None})
            row = next(s for s in summary['collection_status']['sources'] if s['name'] == 'research')
            self.assertEqual(set(row), {'name', 'display_name', 'status', 'count', 'error'})
            self.assertNotIn('source_notes', research)


if __name__ == '__main__':
    unittest.main()
