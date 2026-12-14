"""Natural-language estimate changes update one saved task, including after clarification."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from secretary.agent.planner import make_plan
from secretary.agent.secretary_agent import run_turn
from secretary.storage.task_store import (
    adjust_task_estimate, confirmed_plans, import_records, list_tasks, resolve_plan,
    save_preferences, set_task_completion, set_task_minutes,
)

APP = str(Path(__file__).resolve().parents[1] / 'app.py')


class TaskDurationTest(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / 'tasks.sqlite3'

    def seed(self, key='hw', title='HW3', course='COMS 4995', category='assignment'):
        import_records(self.db, [{'source_id': key, 'title': title, 'course': course, 'category': category,
                                 'due': '2026-12-10', 'source_subject': f'[{course}] {title}',
                                 'excerpt': f'{title} is due December 10.'}])

    def task(self, key='hw'):
        return next(t for t in list_tasks(self.db) if t['source_id'] == key)

    def turn(self, message, **options):
        return run_turn(message, self.db, model=None, extract_model=None, **options)

    def test_chinese_and_english_increments_do_not_create_another_task(self):
        self.seed()
        for message in ('hw3加多半个小时', 'Add 30 minutes to HW3', 'I need an extra half an hour on my HW3',
                        'Add another half an hour to HW3', 'Please can you increase HW3 by 30 minutes?',
                        'HW3 needs 30 minutes more'):
            with self.subTest(message=message):
                set_task_minutes(self.db, 'hw', estimate=60, actual=None)
                turn = self.turn(message)
                self.assertEqual(self.task()['estimate_minutes'], 90)
                self.assertEqual(len(list_tasks(self.db)), 1)
                self.assertIn('60 → 90', turn.text)
                self.assertIn(('update_task_estimate', 'app'), turn.trace)
                self.assertEqual(turn.model_requests, 0)

    def test_explicit_total_replaces_instead_of_adding(self):
        self.seed()
        for message in ('Set the estimate for HW3 to 2 hours', '把HW3的预计时间改成两小时'):
            with self.subTest(message=message):
                self.turn(message)
                self.assertEqual(self.task()['estimate_minutes'], 120)

    def test_ambiguity_keeps_delta_through_course_or_number_reply(self):
        self.seed()
        self.seed('other', course='COMS 4111')
        first = self.turn('hw3加多半个小时')
        self.assertEqual(first.clarify['kind'], 'task_duration')
        self.assertIsNone(self.task()['estimate_minutes'])
        answer = self.turn('COMS4995', pending_duration=first.clarify)
        self.assertEqual(self.task()['estimate_minutes'], 90)
        self.assertIsNone(self.task('other')['estimate_minutes'])
        self.assertIsNone(answer.clarify)
        again = self.turn('Add 30 minutes to HW3')
        choice = again.clarify['choices'].index('other') + 1
        self.turn(str(choice), pending_duration=again.clarify)
        self.assertEqual(self.task('other')['estimate_minutes'], 90)
        self.assertEqual(self.task()['estimate_minutes'], 90)

    def test_specific_course_and_title_change_only_that_task(self):
        self.seed()
        self.seed('other', course='COMS 4111')
        self.turn('COMS4995 HW3加半小时')
        self.assertEqual(self.task()['estimate_minutes'], 90)
        self.assertIsNone(self.task('other')['estimate_minutes'])

    def test_cancel_or_new_topic_does_not_apply_pending_delta(self):
        self.seed()
        self.seed('other', course='COMS 4111')
        for message in ('never mind', '取消', 'what is the deadline of HW3?'):
            with self.subTest(message=message):
                first = self.turn('Add 30 minutes to HW3')
                answer = self.turn(message, pending_duration=first.clarify)
                self.assertIsNone(answer.clarify)
                self.assertTrue(all(t['estimate_minutes'] is None for t in list_tasks(self.db)))

    def test_unrelated_follow_up_does_not_change_an_unlisted_task(self):
        self.seed()
        self.seed('other', course='COMS 4111')
        self.seed('essay', title='Essay', course='COMS 4170')
        first = self.turn('Add 30 minutes to HW3')
        answer = self.turn('COMS4170 Essay', pending_duration=first.clarify)
        self.assertIsNotNone(answer.clarify)
        self.assertTrue(all(t['estimate_minutes'] is None for t in list_tasks(self.db)))

    def test_invalid_missing_negated_or_hypothetical_requests_do_not_write(self):
        self.seed()
        for message in ('HW3加多-30分钟', 'Add 0 minutes to HW3', 'Add 24 hours to HW3',
                        'Add 30 minutes to HW4', "Don't add 30 minutes to HW3", '不要给hw3加半小时',
                        'How can I add 30 minutes to HW3?', 'If I add 30 minutes to HW3, what happens?',
                        'Add 0.1 minutes to HW3', 'Add 1 hour and -15 minutes to HW3'):
            with self.subTest(message=message):
                self.turn(message)
                self.assertIsNone(self.task()['estimate_minutes'])
                self.assertEqual(len(list_tasks(self.db)), 1)

    def test_increment_uses_current_default_or_learned_estimate_and_keeps_actual(self):
        self.seed()
        save_preferences(self.db, {'default_task_minutes': 75})
        self.turn('HW3加半小时')
        self.assertEqual(self.task()['estimate_minutes'], 105)
        set_task_minutes(self.db, 'hw', estimate=None, actual=45)
        for key in ('done1', 'done2'):
            self.seed(key, title=key)
            set_task_minutes(self.db, key, estimate=None, actual=90)
            set_task_completion(self.db, key, True)
        self.turn('HW3加半小时')
        self.assertEqual(self.task()['estimate_minutes'], 120)
        self.assertEqual(self.task()['actual_minutes'], 45)

    def test_non_study_and_completed_items_are_not_edited(self):
        self.seed()
        set_task_completion(self.db, 'hw', True)
        self.assertIn('completed', self.turn('Add 30 minutes to HW3').text)
        self.assertIsNone(self.task()['estimate_minutes'])
        self.seed('payment', title='Tuition', category='payment')
        self.turn('Add 30 minutes to Tuition')
        self.assertIsNone(self.task('payment')['estimate_minutes'])

    def test_confirmed_sessions_are_unchanged_and_new_plan_uses_longer_estimate(self):
        self.seed()
        first = make_plan(self.db, 'saturday', 180, '14:00')
        resolve_plan(self.db, first['plan_id'], approve=True)
        before = confirmed_plans(self.db)
        self.turn('HW3加半小时')
        self.assertEqual(confirmed_plans(self.db), before)
        new = make_plan(self.db, 'sunday', 180, '14:00')
        self.assertEqual(sum((datetime.strptime(b['end'], '%H:%M') - datetime.strptime(b['start'], '%H:%M')).seconds // 60 for b in new['blocks']), 90)

    def test_concurrent_increments_are_not_lost(self):
        self.seed()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: adjust_task_estimate(self.db, 'hw', 15, relative=True), range(2)))
        self.assertTrue(all(r['status'] == 'updated' for r in results))
        self.assertEqual(self.task()['estimate_minutes'], 90)

    def test_frontend_retains_operation_after_task_selection(self):
        self.seed()
        self.seed('other', course='COMS 4111')
        with patch.dict(os.environ, {'STUDENT_SECRETARY_DB': str(self.db)}), patch(
                'secretary.agent.secretary_agent.chat_model', return_value=None):
            app = AppTest.from_file(APP, default_timeout=30).run()
            app.chat_input[0].set_value('hw3加多半个小时').run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state['pending_duration']['request']['minutes'], 30)
            app.chat_input[0].set_value('COMS4995').run()
            self.assertFalse(app.exception)
            self.assertIsNone(app.session_state['pending_duration'])
            app.run()
            self.assertFalse(app.exception)
        self.assertEqual(self.task()['estimate_minutes'], 90)
        self.assertIsNone(self.task('other')['estimate_minutes'])
