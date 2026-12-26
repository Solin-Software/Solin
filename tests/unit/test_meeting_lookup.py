import unittest

from solin.features.meetings.directory import matches, schedule


def published(**fields: object) -> dict:
    return {"items": [{"congregationMeetings": [{"id": "selected", **fields}]}]}


class DirectoryTests(unittest.TestCase):
    def test_suggestions_require_usable_text_and_keep_distinct_same_name_congregations(self) -> None:
        rows = matches(
            [
                None,
                {"name": "North"},
                {"congregationGuid": 12, "name": "North"},
                {"congregationGuid": "bad", "name": "\ud800"},
                {"congregationGuid": "bad", "name": "  "},
                {"congregationGuid": "a", "name": " North ", "formattedName": "North (1)"},
                {"congregationGuid": "b", "name": "North", "formattedName": None},
            ]
        )
        self.assertEqual(
            [(r.guid, r.name, r.formatted_name) for r in rows],
            [("a", "North", "North (1)"), ("b", "North", "North")],
        )

    def test_limit_counts_only_usable_results(self) -> None:
        rows = matches([{}] + [{"name": "North", "congregationGuid": str(i)} for i in range(25)])
        self.assertEqual([r.guid for r in rows], [str(i) for i in range(20)])

    def test_valid_empty_results_are_distinct_from_malformed_envelopes(self) -> None:
        self.assertFalse(matches([]))
        self.assertFalse(schedule({"items": []}, "selected"))
        with self.assertRaises(ValueError):
            matches({"items": []})
        for payload in (None, {}, {"items": {}}, {"items": [{"congregationMeetings": "wrong"}]}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                schedule(payload, "selected")

    def test_keeps_api_weekdays_and_discards_invalid_slots_independently(self) -> None:
        for day in range(7):
            data = published(
                midweekMeetingDay=day,
                midweekMeetingTime="00:05:00",
                weekendMeetingDay=day,
                weekendMeetingTime="23:59",
            )
            with self.subTest(day=day):
                expected = {
                    "weekend": {"day": day, "time": "23:59"},
                    "midweek": {"day": day, "time": "00:05"},
                }
                self.assertEqual(schedule(data, "selected"), expected)

    def test_invalid_days_and_malformed_times_never_fill_a_slot(self) -> None:
        for day in (True, 2.0, "3", -1, 7, None, []):
            with self.subTest(day=day):
                self.assertFalse(
                    schedule(published(midweekMeetingDay=day, midweekMeetingTime="19:00"), "selected")
                )
        for time in (None, 945, "9:30", "24:00", "10:60", "12:30:60", "09:00bad", "1１:00"):
            with self.subTest(time=time):
                self.assertFalse(
                    schedule(published(weekendMeetingDay=0, weekendMeetingTime=time), "selected")
                )
