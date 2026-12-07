"""Feature flags per HTTP: avaluació per usuari i protecció de la ruta marcada."""
import unittest

from app.api.deps import get_flag_config
from app.core.feature_flags import parse_config
from app.main import app
from integration_support import IntegrationTestCase


class FeatureFlagsIntegrationTest(IntegrationTestCase):
    database_prefix = "feature_flags_integration_test_"

    def use_flags(self, feature_flags: str, developers: str = "") -> None:
        config = parse_config({"FEATURE_FLAGS": feature_flags, "FEATURE_DEVELOPERS": developers})
        app.dependency_overrides[get_flag_config] = lambda: config
        self.addCleanup(app.dependency_overrides.pop, get_flag_config, None)

    def test_visitor_receives_only_evaluated_booleans(self):
        self.use_flags("demo_banner=on")

        response = self.anonymous.get("/api/feature-flags")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"demo_banner": True})

    def test_flags_default_to_off(self):
        self.use_flags("")

        self.assertEqual(self.anonymous.get("/api/feature-flags").json(), {"demo_banner": False})

    def test_developers_value_depends_on_the_session_user(self):
        developer = self.new_actor()
        other = self.new_actor()
        self.use_flags("demo_banner=developers", developers=str(developer.id))

        self.assertEqual(developer.client.get("/api/feature-flags").json(), {"demo_banner": True})
        self.assertEqual(other.client.get("/api/feature-flags").json(), {"demo_banner": False})
        self.assertEqual(self.anonymous.get("/api/feature-flags").json(), {"demo_banner": False})

    def test_invalid_session_cookie_is_treated_as_a_visitor(self):
        self.use_flags("demo_banner=developers", developers="1")

        response = self.anonymous.get("/api/feature-flags", headers={"Cookie": "session=forged"})

        self.assertEqual((response.status_code, response.json()), (200, {"demo_banner": False}))

    def test_flagged_route_is_hidden_while_the_flag_is_off(self):
        developer = self.new_actor()
        other = self.new_actor()
        self.use_flags("demo_banner=developers", developers=str(developer.id))

        self.assertEqual(developer.client.get("/api/feature-flags/demo").status_code, 200)
        self.assertEqual(other.client.get("/api/feature-flags/demo").status_code, 404)
        self.assertEqual(self.anonymous.get("/api/feature-flags/demo").status_code, 404)

    def test_kill_switch_hides_the_route_for_everyone(self):
        developer = self.new_actor()
        self.use_flags("demo_banner=off", developers=str(developer.id))

        response = developer.client.get("/api/feature-flags/demo")

        self.assertEqual((response.status_code, response.json()), (404, {"detail": "Not Found"}))


if __name__ == "__main__":
    unittest.main()
