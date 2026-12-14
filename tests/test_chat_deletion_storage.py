import json
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from secretary.storage.task_store import (
    delete_selection,
    get_plan,
    import_records,
    list_tasks,
    open_tasks,
    planning_inputs,
    resolve_plan,
    save_manual_task,
    save_plan_draft,
    task_deletion_effects,
    update_task_due,
)


class ChatDeletionStorageTest(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def add_task(self, source_id, due="2026-12-31", title="HW3"):
        import_records(self.database, [{
            "source_id": source_id, "source_subject": "Course", "excerpt": "Fixture",
            "title": title, "due": due,
        }])

    def task_item(self, source_id):
        task = next(task for task in list_tasks(self.database) if task["source_id"] == source_id)
        return {"kind": "task", "id": source_id, "snapshot": task}

    def block(self, source_id=None, *, day="2026-12-05", start="14:00", end="15:00", title="HW3"):
        block = {"day": day, "start": start, "end": end, "title": title, "due": "2026-12-31"}
        if source_id is not None:
            block["task_id"] = source_id
        return block

    def save_plan(self, *blocks, budgets=None, confirm=True):
        days = sorted({block["day"] for block in blocks} | (budgets or {}).keys())
        proposal = {"day": days[0], "days": days, "blocks": list(blocks), "minutes": 120, "start": "14:00"}
        if budgets is not None:
            proposal["budgets"] = budgets
        plan_id = save_plan_draft(self.database, planning_inputs(self.database)["snapshot"], proposal)
        if confirm:
            self.assertEqual(resolve_plan(self.database, plan_id, approve=True), "confirmed")
        return plan_id

    def test_effects_capture_exact_blocks_in_plan_and_index_order(self):
        title = "Read *chapter*\n[notes]"
        self.add_task("a", title=title)
        self.add_task("b")
        first = self.block("a", title=title)
        other = self.block("b", start="15:00", end="16:00")
        second = self.block("a", start="16:00", end="17:00", title=title)
        third = self.block("a", day="2026-12-06", title=title)
        first_plan = self.save_plan(first, other, second)
        second_plan = self.save_plan(third)
        draft = self.save_plan(self.block("a", day="2026-12-07"), confirm=False)

        effects = task_deletion_effects(self.database, ["a"])
        self.assertFalse(effects["legacy_warning"])
        self.assertEqual([(s["plan_id"], s["index"], s["block"]) for s in effects["sessions"]],
                         [(first_plan, 0, first), (first_plan, 2, second), (second_plan, 0, third)])
        label = effects["sessions"][0]["label"]
        self.assertIn(r"Read \*chapter\* \[notes\]", label)
        self.assertIn("2026-12-05 14:00–15:00", label)
        changed_blocks = [{**first, "detail": "renumbered"}, other, second]
        with closing(open_tasks(self.database)) as connection, connection:
            connection.execute(
                "UPDATE plans SET proposal = json_set(proposal, '$.blocks', json(?)) WHERE id = ?",
                (json.dumps(changed_blocks), first_plan),
            )
        items = [self.task_item("a")]
        self.assertEqual(delete_selection(self.database, items, task_effects=effects), {"status": "stale"})
        self.assertEqual(get_plan(self.database, first_plan)["blocks"], changed_blocks)
        effects = task_deletion_effects(self.database, ["a"])
        self.assertEqual(effects["sessions"][0]["label"], label)
        self.assertEqual(delete_selection(self.database, items, task_effects=effects), {"status": "deleted"})
        self.assertEqual(get_plan(self.database, first_plan)["blocks"], [other])
        self.assertEqual(get_plan(self.database, second_plan)["status"], "canceled")
        self.assertEqual(resolve_plan(self.database, draft, approve=True), "stale")

    def test_task_effects_are_required_and_new_sessions_stale_the_whole_selection(self):
        self.add_task("a")
        self.add_task("b")
        other = self.save_plan(self.block("b"))
        before = get_plan(self.database, other)
        items = [self.task_item("a"), {"kind": "plan", "id": other, "snapshot": before}]
        effects = task_deletion_effects(self.database, ["a"])
        self.assertEqual(effects, {"sessions": [], "legacy_warning": False})
        self.assertEqual(delete_selection(self.database, items), {"status": "stale"})

        linked = self.save_plan(self.block("a", day="2026-12-06"))
        self.assertEqual(delete_selection(self.database, items, task_effects=effects), {"status": "stale"})
        self.assertEqual(get_plan(self.database, other), before)
        self.assertEqual(get_plan(self.database, linked)["status"], "confirmed")
        self.assertEqual({t["source_id"] for t in list_tasks(self.database)}, {"a", "b"})

    def test_legacy_match_uses_historical_title_and_due_instead_of_current_collision(self):
        self.add_task("original")
        plan_id = self.save_plan(self.block())
        self.assertTrue(update_task_due(self.database, self.task_item("original")["snapshot"], date(2026, 12, 30)))
        self.add_task("later")
        collision = task_deletion_effects(self.database, ["later"])
        self.assertEqual(collision, {"sessions": [], "legacy_warning": False})

        effects = task_deletion_effects(self.database, ["original"])
        self.assertEqual([s["plan_id"] for s in effects["sessions"]], [plan_id])
        self.assertEqual(delete_selection(self.database, [self.task_item("original")], task_effects=effects),
                         {"status": "deleted"})
        self.assertEqual(get_plan(self.database, plan_id)["status"], "canceled")
        self.assertEqual([t["source_id"] for t in list_tasks(self.database)], ["later"])

    def test_legacy_ambiguity_uses_all_historical_matches_and_is_part_of_confirmation(self):
        self.add_task("a")
        self.add_task("b")
        plan_id = self.save_plan(self.block())
        self.assertTrue(update_task_due(self.database, self.task_item("b")["snapshot"], date(2026, 12, 30)))
        effects = task_deletion_effects(self.database, ["a"])
        self.assertEqual(effects, {"sessions": [], "legacy_warning": True})
        all_effects = task_deletion_effects(self.database, ["a", "b"])
        self.assertFalse(all_effects["legacy_warning"])
        self.assertEqual([s["plan_id"] for s in all_effects["sessions"]], [plan_id])
        items = [self.task_item("a")]
        self.assertEqual(delete_selection(self.database, items, task_effects={**effects, "legacy_warning": False}),
                         {"status": "stale"})
        self.assertEqual(delete_selection(self.database, items, task_effects=effects), {"status": "deleted"})
        self.assertEqual(get_plan(self.database, plan_id)["blocks"], [self.block()])
        self.assertEqual(task_deletion_effects(self.database, ["b"]), effects)

    def test_manual_deadline_change_relinks_confirmed_blocks_and_stales_draft(self):
        save_manual_task(self.database, "HW3", date(2026, 12, 31))
        [task] = list_tasks(self.database)
        explicit = self.block(task["source_id"])
        legacy = self.block(start="15:00", end="16:00")
        confirmed = self.save_plan(explicit, legacy)
        draft = self.save_plan(explicit, confirm=False)

        self.assertTrue(update_task_due(self.database, task, date(2026, 12, 30)))
        [updated] = list_tasks(self.database)
        self.assertNotEqual(updated["source_id"], task["source_id"])
        self.assertEqual(get_plan(self.database, confirmed)["blocks"],
                         [{**explicit, "task_id": updated["source_id"]}, legacy])
        self.assertEqual(resolve_plan(self.database, draft, approve=True), "stale")
        self.assertEqual(get_plan(self.database, draft)["blocks"], [explicit])

        effects = task_deletion_effects(self.database, [updated["source_id"]])
        self.assertEqual([s["index"] for s in effects["sessions"]], [0, 1])
        self.assertEqual(delete_selection(self.database, [self.task_item(updated["source_id"])], task_effects=effects),
                         {"status": "deleted"})
        self.assertEqual(get_plan(self.database, confirmed)["status"], "canceled")

    def test_standalone_session_and_plan_deletion_preserve_untouched_budgets_and_tasks(self):
        self.add_task("a")
        self.add_task("b")
        alternate = self.block("b", start="15:00", end="16:00")
        another_day = self.block("a", day="2026-12-06", start="16:00", end="17:00")
        budgets = {
            "2026-12-05": {"minutes": 150, "start": "14:00"},
            "2026-12-06": {"minutes": 180, "start": "15:00"},
            "2026-12-07": {"minutes": 120, "start": "10:00"},
        }
        plan_id = self.save_plan(self.block("a"), alternate, another_day, budgets=budgets)
        plan = get_plan(self.database, plan_id)
        item = {"kind": "session", "id": plan_id, "snapshot": plan, "index": 0}
        self.assertEqual(delete_selection(self.database, [item]), {"status": "deleted"})
        saved = get_plan(self.database, plan_id)
        self.assertEqual(saved["blocks"], [alternate, another_day])
        self.assertEqual(saved["days"], plan["days"])
        self.assertEqual(saved["budgets"], {**budgets, "2026-12-05": {"minutes": 60, "start": "15:00"}})

        self.assertEqual(delete_selection(self.database, [{**item, "snapshot": saved}]), {"status": "deleted"})
        saved = get_plan(self.database, plan_id)
        self.assertEqual(saved["day"], "2026-12-06")
        self.assertEqual(saved["budgets"], {day: budget for day, budget in budgets.items() if day != "2026-12-05"})
        self.assertEqual(delete_selection(self.database, [{"kind": "plan", "id": plan_id, "snapshot": saved}]),
                         {"status": "deleted"})
        self.assertEqual(get_plan(self.database, plan_id)["status"], "canceled")
        self.assertEqual({t["source_id"] for t in list_tasks(self.database)}, {"a", "b"})
