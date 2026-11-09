"""Tests for investigation.py: entity collection, correlation, input parsing.

The heavy module functions (email, username, website, ...) shell out to
external tools, so only the pure logic is tested here with crafted results.
"""

import unittest
from unittest import mock

from helpers import imp

inv = imp("investigation")


def _entities():
    return {
        "emails": set(), "domains": set(), "ips": set(),
        "orgs": set(), "asns": set(), "phones": set(),
    }


class CollectEntitiesTest(unittest.TestCase):
    def test_website_whois_entities(self):
        results = {
            "website": {
                "dns_records": {"A": "1.2.3.4, 5.6.7.8"},
                "whois": {
                    "Organization": "Acme Inc",
                    "Registrant Email": "a@acme.com, b@acme.com",
                    "Phone": "+1 555 0100",
                },
            },
            "email": {},
        }
        entities = _entities()
        inv._collect_entities(results, entities)
        self.assertIn("1.2.3.4", entities["ips"])
        self.assertIn("5.6.7.8", entities["ips"])
        self.assertIn("Acme Inc", entities["orgs"])
        self.assertIn("a@acme.com", entities["emails"])
        self.assertIn("b@acme.com", entities["emails"])
        self.assertIn("acme.com", entities["domains"])
        self.assertIn("+1 555 0100", entities["phones"])

    def test_phone_region_collected(self):
        results = {"phone": {"phonenumbers": {"region": "Singapore"}}}
        entities = _entities()
        inv._collect_entities(results, entities)
        self.assertEqual(entities["regions"], {"Singapore"})

    def test_certificate_transparency_names_are_domains(self):
        results = {"website": {"ct": ["www.example.com", "mail.example.com"],
                               "whois": {"Registrant Organization": "Acme Ltd"}}}
        entities = _entities()
        inv._collect_entities(results, entities)
        self.assertIn("www.example.com", entities["domains"])
        self.assertIn("mail.example.com", entities["domains"])
        self.assertIn("Acme Ltd", entities["orgs"])


class CorrelateTest(unittest.TestCase):
    def test_email_domain_matches_website(self):
        inputs = {"email": "a@x.com", "website": "x.com"}
        corr = inv._correlate(inputs, {"email": {}, "website": {}}, {"domains": {"x.com"}})
        self.assertTrue(
            any(c["type"] == "match" and "matches website" in c["desc"] for c in corr)
        )

    def test_phone_region_matches_whois_country(self):
        # phonenumbers reports the ISO region code ("SG"), matching WHOIS country.
        inputs = {"phone": "+65 8526 0980"}
        results = {
            "phone": {"phonenumbers": {"region": "SG"}},
            "website": {"whois": {"Country": "SG"}},
        }
        corr = inv._correlate(inputs, results, _entities())
        self.assertTrue(
            any(c["type"] == "match" and "Phone region matches" in c["desc"] for c in corr)
        )

    def test_username_total_counted(self):
        inputs = {"username": "jdoe"}
        results = {"username": {"all_4": [{"domain": "a.com"}, {"domain": "b.com"}]}}
        corr = inv._correlate(inputs, results, _entities())
        self.assertTrue(any("Username found on 2 platforms" in c["desc"] for c in corr))


class CountryMatchTest(unittest.TestCase):
    """``_country_matches`` compares an ISO alpha-2 phone region against a
    free-text WHOIS country. It used to do that with substring containment,
    which matched unrelated countries; these pin the exact behaviour.
    """

    def test_codes_and_canonical_names_match(self):
        for code, country in (("GB", "United Kingdom"), ("US", "United States"),
                              ("DE", "Germany"), ("CA", "Canada"), ("SG", "Singapore"),
                              ("RU", "russia"), ("FR", "fr")):
            self.assertTrue(inv._country_matches(code, country), f"{code}/{country}")

    def test_registry_spellings_match(self):
        for code, country in (("KR", "Korea, Republic of"), ("CI", "Cote d'Ivoire"),
                              ("US", "USA"), ("GB", "Great Britain"), ("BO", "Bolivia")):
            self.assertTrue(inv._country_matches(code, country), f"{code}/{country}")

    def test_unrelated_countries_do_not_match(self):
        # Every one of these was a false positive under substring matching:
        # "us" in "russia", "ch" in "china", "in" in "indonesia", "uk" in
        # "ukraine", "us" in "austria", "de" in "denmark".
        for code, country in (("US", "russia"), ("CH", "china"), ("IN", "indonesia"),
                              ("GB", "Ukraine"), ("US", "Austria"), ("DE", "Denmark"),
                              ("GB", "US"), ("IN", "Iran")):
            self.assertFalse(inv._country_matches(code, country), f"{code}/{country}")

    def test_missing_or_malformed_input_is_not_a_match(self):
        for code, country in (("", "US"), ("USA", "US"), ("GB", ""), (None, None),
                              ("1", "US"), ("GB", "1")):
            self.assertFalse(inv._country_matches(code, country), f"{code!r}/{country!r}")

    def test_no_match_surfaces_as_a_correlation(self):
        """A US number against a Russian domain must not be reported as a match."""
        results = {"phone": {"phonenumbers": {"region": "US"}},
                   "website": {"whois": {"Country": "Russia"}}}
        corr = inv._correlate({"phone": "+1 202 555 0143"}, results, _entities())
        self.assertFalse(any("Phone region matches" in c["desc"] for c in corr))

    def test_real_match_still_surfaces(self):
        results = {"phone": {"phonenumbers": {"region": "GB"}},
                   "website": {"whois": {"Country": "United Kingdom"}}}
        corr = inv._correlate({"phone": "+44 7700 900123"}, results, _entities())
        self.assertTrue(any(c["type"] == "match" and "Phone region matches" in c["desc"]
                            for c in corr))


class InvestigateTest(unittest.TestCase):
    def test_runs_modules_and_collects_entities(self):
        email_mod = imp("email")
        username_mod = imp("username")
        phone_mod = imp("phone")
        website_mod = imp("website")
        with mock.patch.object(inv, "_quick_resolve", return_value=None), \
             mock.patch.object(email_mod, "email",
                               return_value={"both": [], "holehe_only": [],
                                             "user_scanner_only": [], "blackbird_only": [],
                                             "breach": {"found": 0}}) as em, \
             mock.patch.object(username_mod, "username",
                               return_value={"all_4": [{"domain": "gh.com"}],
                                             "breach": {"found": 0}}) as um, \
             mock.patch.object(phone_mod, "phone",
                               return_value={"phonenumbers": {"error": "no tools"}}) as pm, \
             mock.patch.object(website_mod, "website",
                               return_value={"dns_records": {"A": "1.2.3.4"},
                                             "whois": {"Organization": "Acme"}}) as wm:
            r = inv.investigate({"email": "a@x.com", "username": "jdoe",
                                 "phone": "+15550000", "website": "x.com"})

        em.assert_called_once_with("a@x.com")
        um.assert_called_once_with("jdoe")
        pm.assert_called_once_with("+15550000")
        wm.assert_called_once_with("x.com")
        self.assertIn("email", r["results"])
        self.assertIn("username", r["results"])
        self.assertIn("website", r["results"])
        # Input-derived entities survive even when the phone module errored.
        self.assertIn("x.com", r["entities"]["domains"])
        self.assertIn("a@x.com", r["entities"]["emails"])

    def test_website_url_is_normalized_to_a_host(self):
        website_mod = imp("website")
        with mock.patch.object(inv, "_quick_resolve", return_value=None), \
             mock.patch.object(website_mod, "website", return_value={}) as wm:
            r = inv.investigate({"website": "https://Example.com/path?q=1"})
        wm.assert_called_once_with("example.com")
        self.assertIn("example.com", r["entities"]["domains"])
        self.assertNotIn("https://Example.com/path?q=1", r["entities"]["domains"])

    def test_missing_modules_are_skipped(self):
        email_mod = imp("email")
        username_mod = imp("username")
        with mock.patch.object(inv, "_quick_resolve", return_value=None), \
             mock.patch.object(email_mod, "email",
                               return_value={"both": [], "breach": {"found": 0}}), \
             mock.patch.object(username_mod, "username",
                               return_value={"all_4": [], "breach": {"found": 0}}):
            r = inv.investigate({"username": "onlyme"})
        self.assertNotIn("email", r["results"])
        self.assertIn("username", r["results"])


class RunnerInputTest(unittest.TestCase):
    """The dashboard replaced the CLI's ``_parse_investigation_input``
    helper with structured form fields, so the merged equivalent is
    ``runner.run_investigate``'s own input normalisation."""

    def test_blank_core_inputs_are_dropped(self):
        from spyglass_pro import runner
        with mock.patch.object(inv, "investigate",
                               return_value={"entities": {}, "correlations": []}) as m:
            runner.run_investigate({"email": "a@x.com", "username": "  "})
        m.assert_called_once_with({"email": "a@x.com"})

    def test_whitespace_only_payload_is_rejected(self):
        from spyglass_pro import runner
        r = runner.run_investigate({"email": "   ", "username": ""})
        self.assertIn("error", r)
        self.assertIn("at least one", r["error"])

    def test_one_leg_with_no_anchor_is_refused(self):
        """A single account described alone is a profile lookup, not an
        investigation: nothing corroborates it, so the model would be one
        account asserted to be somebody."""
        from spyglass_pro import runner
        with mock.patch.object(inv, "investigate") as engine, \
             mock.patch.object(runner, "run_social") as social:
            r = runner.run_investigate({
                "social": [{"platform": "x", "handle": "analyst"}]})
        self.assertIn("error", r)
        self.assertIn("2 social legs", r["error"])
        engine.assert_not_called()
        social.assert_not_called()

    def test_two_legs_and_no_anchor_run_a_profile_only_model(self):
        from spyglass_pro import runner
        with mock.patch.object(inv, "investigate",
                               return_value={"entities": {}, "correlations": []}), \
             mock.patch.object(
                runner, "run_social",
                side_effect=lambda p, h, o, **k: {"platform": p, "handle": h,
                                                  "found": True,
                                                  "display_name": h.title()}) as social:
            r = runner.run_investigate({
                "social": [{"platform": "x", "handle": "analyst"},
                           {"platform": "keybase", "handle": "analyst"}]})
        self.assertEqual([c[0][:2] for c in social.call_args_list],
                         [("x", "analyst"), ("keybase", "analyst")])
        self.assertNotIn("error", r)
        self.assertEqual(r["person"]["schema"], "spyglass.person/1")
        self.assertEqual(len(r["person"]["accounts"]), 2)
        self.assertTrue(any("No anchor input" in note
                            for note in r["person"]["notes"]))
        # The case title names what the run covered, not an empty string.
        self.assertIn("@analyst (x)", r["summary"])
        self.assertEqual(r["normalized"]["target"], "@analyst (x), @analyst (keybase)")
        self.assertTrue(any("no anchor input" in line for line in r["progress"]))

    def test_the_ui_cap_is_published_and_is_the_enforced_one(self):
        """The dashboard used to hardcode six. It now reads the number off
        /api/status, so the published cap must be the cap the payload walk
        actually applies — otherwise one of them silently drifts."""
        from spyglass_pro import runner
        from spyglass_pro.app import app
        data = app.test_client().get("/api/status").get_json()
        self.assertEqual(data["max_social_legs"], runner._MAX_SOCIAL_LEGS)
        legs = [{"platform": "x", "handle": f"user{i}"}
                for i in range(runner._MAX_SOCIAL_LEGS + 1)]
        specs, rejected = runner._social_legs_payload({"social": legs})
        self.assertEqual(len(specs), runner._MAX_SOCIAL_LEGS)
        self.assertTrue(any("at most" in note for note in rejected),
                        "dropping the extra leg must be stated, not silent")

    def test_a_leg_with_no_handle_cannot_satisfy_the_two_leg_gate(self):
        from spyglass_pro import runner
        r = runner.run_investigate({
            "social": [{"platform": "x", "handle": "analyst"},
                       {"platform": "keybase", "handle": ""}]})
        self.assertIn("error", r)

    def test_social_legs_run_for_every_platform(self):
        """Any registered platform can feed the person model; the deleted
        IP/Lens engines have no dispatch left, even with an `ip` key."""
        from spyglass_pro import runner
        self.assertFalse(hasattr(runner, "run_lens"))
        with mock.patch.object(inv, "investigate",
                               return_value={"entities": {}, "correlations": []}), \
             mock.patch.object(runner, "run_social",
                               side_effect=lambda p, h, o, **k: {"platform": p,
                                                                 "handle": h}) as social:
            r = runner.run_investigate({
                "website": "example.com", "ip": "8.8.8.8",
                "social": [{"platform": "x", "handle": "@analyst"},
                           {"platform": "keybase", "handle": "analyst"}]})
        self.assertEqual([c[0][:2] for c in social.call_args_list],
                         [("x", "analyst"), ("keybase", "analyst")])
        self.assertEqual([leg["platform"] for leg in r["social"]], ["x", "keybase"])
        self.assertNotIn("ip_recon", r)

    def test_unknown_platform_and_bad_handle_are_skipped(self):
        from spyglass_pro import runner
        with mock.patch.object(inv, "investigate",
                               return_value={"entities": {}, "correlations": []}), \
             mock.patch.object(runner, "run_social") as social:
            r = runner.run_investigate({
                "email": "a@x.com",
                "social": [{"platform": "myspace", "handle": "a"},
                           {"platform": "x", "handle": "two words"}]})
        social.assert_not_called()
        self.assertNotIn("social", r)
        self.assertTrue(any("unknown platform" in line for line in r["progress"]))

    def test_failed_leg_stays_a_wall(self):
        from spyglass_pro import runner
        with mock.patch.object(inv, "investigate",
                               return_value={"entities": {}, "correlations": []}), \
             mock.patch.object(runner, "run_social",
                               return_value={"platform": "x", "error": "429"}):
            r = runner.run_investigate({"email": "a@x.com",
                                        "social": [{"platform": "x", "handle": "a"}]})
        self.assertEqual(r["social"], [{"platform": "x", "error": "429"}])
        self.assertTrue(any("social leg failed" in note for note in r["person"]["notes"]))

    def test_tracked_target_reads_the_snapshot_without_a_request(self):
        from spyglass_pro import runner
        stored = {"platform": "bluesky", "handle": "a.bsky.social", "found": True,
                  "display_name": "Analyst", "proven_links": [], "external_links": []}
        with mock.patch.object(inv, "investigate",
                               return_value={"entities": {}, "correlations": []}), \
             mock.patch("spyglass_pro.social.tracking.get_target",
                        return_value={"platform": "bluesky", "handle": "a.bsky.social"}), \
             mock.patch("spyglass_pro.social.tracking.latest_snapshot",
                        return_value=stored) as snapshot, \
             mock.patch.object(runner, "run_social") as social:
            r = runner.run_investigate({"email": "a@x.com",
                                        "social": [{"platform": "bluesky", "target_id": 7}]})
        social.assert_not_called()
        snapshot.assert_called_once_with(7)
        self.assertEqual(r["social"][0]["source"], "snapshot")
        self.assertEqual(r["person"]["names"][0]["value"], "Analyst")

    def test_optional_legs_absent_by_default(self):
        from spyglass_pro import runner
        with mock.patch.object(inv, "investigate",
                               return_value={"entities": {}, "correlations": []}):
            r = runner.run_investigate({"email": "a@x.com"})
        self.assertNotIn("ip_recon", r)
        self.assertNotIn("instacloak", r)


if __name__ == "__main__":
    unittest.main()
