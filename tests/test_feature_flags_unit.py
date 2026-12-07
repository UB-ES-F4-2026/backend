"""Proves unitàries de l'avaluació de feature flags (sense BD ni HTTP)."""
import unittest
from datetime import UTC, date, datetime

from app.core.feature_flags import (
    FLAGS,
    FeatureFlag,
    FlagConfig,
    Rollout,
    bucket,
    evaluate_all,
    is_enabled,
    parse_config,
    parse_value,
)

FLAG = FeatureFlag(
    name="new_flow",
    description="Flag de prova.",
    reference="#0",
    expires=date(2099, 1, 1),
)
REGISTRY = {FLAG.name: FLAG}


def config(value: str, developers: str = "") -> FlagConfig:
    return parse_config(
        {"FEATURE_FLAGS": f"new_flow={value}", "FEATURE_DEVELOPERS": developers}, REGISTRY
    )


class ParseValueTest(unittest.TestCase):
    def test_named_values(self):
        self.assertEqual(parse_value("on"), Rollout(percent=100, developers=True))
        self.assertEqual(parse_value("off"), Rollout(percent=0, developers=False))
        self.assertEqual(parse_value("developers"), Rollout(percent=0, developers=True))
        self.assertEqual(parse_value(" ON "), Rollout(percent=100, developers=True))

    def test_percentage_limits(self):
        self.assertEqual(parse_value("0"), Rollout(percent=0, developers=True))
        self.assertEqual(parse_value("100"), Rollout(percent=100, developers=True))
        self.assertEqual(parse_value("25"), Rollout(percent=25, developers=True))

    def test_invalid_values_are_rejected(self):
        for value in ("", "101", "-1", "2.5", "yes", "true"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_value(value)


class ParseConfigTest(unittest.TestCase):
    def test_missing_flag_takes_its_default(self):
        result = parse_config({}, REGISTRY)

        self.assertEqual(result.rollouts, {"new_flow": Rollout(percent=0, developers=False)})
        self.assertEqual(result.developers, frozenset())

    def test_environment_overrides_default_and_tolerates_spaces(self):
        result = parse_config(
            {"FEATURE_FLAGS": " new_flow = 30 , ", "FEATURE_DEVELOPERS": " 3, 7 ,"}, REGISTRY
        )

        self.assertEqual(result.rollouts["new_flow"], Rollout(percent=30, developers=True))
        self.assertEqual(result.developers, frozenset({3, 7}))

    def test_unknown_flag_is_ignored_with_a_warning(self):
        with self.assertLogs("app.core.feature_flags", level="WARNING") as logs:
            result = parse_config({"FEATURE_FLAGS": "retired_flag=on"}, REGISTRY)

        self.assertNotIn("retired_flag", result.rollouts)
        self.assertIn("retired_flag", logs.output[0])

    def test_malformed_entries_stop_startup(self):
        for environ in (
            {"FEATURE_FLAGS": "new_flow"},
            {"FEATURE_FLAGS": "=on"},
            {"FEATURE_FLAGS": "new_flow=maybe"},
            {"FEATURE_DEVELOPERS": "3,admin"},
        ):
            with self.subTest(environ=environ), self.assertRaises(ValueError):
                parse_config(environ, REGISTRY)


class IsEnabledTest(unittest.TestCase):
    def test_on_reaches_everyone_including_visitors(self):
        self.assertTrue(is_enabled("new_flow", None, config("on")))
        self.assertTrue(is_enabled("new_flow", 12345, config("on")))

    def test_off_is_a_kill_switch_also_for_developers(self):
        result = config("off", developers="7")

        self.assertFalse(is_enabled("new_flow", 7, result))
        self.assertFalse(is_enabled("new_flow", None, result))

    def test_developers_value_reaches_only_developers(self):
        result = config("developers", developers="7")

        self.assertTrue(is_enabled("new_flow", 7, result))
        self.assertFalse(is_enabled("new_flow", 8, result))
        self.assertFalse(is_enabled("new_flow", None, result))

    def test_canary_includes_developers_and_excludes_visitors(self):
        result = config("1", developers="7")

        self.assertTrue(is_enabled("new_flow", 7, result))
        self.assertFalse(is_enabled("new_flow", None, result))

    def test_canary_reaches_users_whose_bucket_is_below_the_percentage(self):
        result = config("30")

        for user_id in range(1, 200):
            with self.subTest(user_id=user_id):
                self.assertEqual(
                    is_enabled("new_flow", user_id, result), bucket("new_flow", user_id) < 30
                )

    def test_raising_the_percentage_never_removes_a_user(self):
        users = range(1, 1001)
        at_10 = {user for user in users if is_enabled("new_flow", user, config("10"))}
        at_50 = {user for user in users if is_enabled("new_flow", user, config("50"))}

        self.assertLessEqual(at_10, at_50)
        # Prou usuaris perquè la proporció sigui aproximada sense ser fràgil.
        self.assertTrue(50 <= len(at_10) <= 150, len(at_10))
        self.assertTrue(400 <= len(at_50) <= 600, len(at_50))

    def test_unknown_flag_is_a_programming_error(self):
        with self.assertRaises(KeyError):
            is_enabled("missing", 1, config("on"))


class BucketTest(unittest.TestCase):
    def test_bucket_is_stable_and_in_range(self):
        self.assertEqual(bucket("new_flow", 42), bucket("new_flow", 42))
        self.assertTrue(all(0 <= bucket("new_flow", user) < 100 for user in range(500)))

    def test_each_flag_samples_different_users(self):
        users = range(1, 1001)
        first = {user for user in users if bucket("first", user) < 10}
        second = {user for user in users if bucket("second", user) < 10}

        self.assertNotEqual(first, second)


class EvaluateAllTest(unittest.TestCase):
    def test_returns_only_booleans_for_every_registered_flag(self):
        self.assertEqual(evaluate_all(None, parse_config({}, REGISTRY)), {"new_flow": False})


class RegistryTest(unittest.TestCase):
    def test_defaults_are_valid_values(self):
        for flag in FLAGS.values():
            with self.subTest(flag=flag.name):
                parse_value(flag.default)

    def test_no_flag_has_expired(self):
        # «Time bomb»: un flag caducat fa fallar la CI fins que s'elimina o es justifica una pròrroga.
        today = datetime.now(UTC).date()
        for flag in FLAGS.values():
            with self.subTest(flag=flag.name):
                self.assertGreaterEqual(
                    flag.expires, today,
                    f"{flag.name} va caducar el {flag.expires}: elimina'l o amplia'n la data a la PR",
                )


if __name__ == "__main__":
    unittest.main()
