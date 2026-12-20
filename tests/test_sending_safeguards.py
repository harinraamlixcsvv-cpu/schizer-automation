import unittest

from mailmate_config import resolve_env, resolve_generation_model
from mailmate_policy import dry_run_from_env, live_send_enabled, row_is_send_eligible


BASE = {
    "permission": "YES",
    "sent": "No",
    "status": "DRAFT GENERATED",
    "recipient": "participant@example.org",
    "message_id": "gmail-message-id",
    "thread_id": "gmail-thread-id",
}


def eligible(**changes):
    return row_is_send_eligible(**(BASE | changes))


class SendingSafeguardTests(unittest.TestCase):
    def test_column_g_must_explicitly_say_yes(self):
        for value in ("", "No", "Pending", "TRUE", "1"):
            with self.subTest(permission=value):
                self.assertFalse(eligible(permission=value))
        # Match the notebook's whitespace and case normalization.
        self.assertTrue(eligible(permission=" yes "))

    def test_only_generated_unsent_rows_with_identifiers_are_eligible(self):
        self.assertTrue(eligible())
        self.assertFalse(eligible(sent="YES"))
        self.assertFalse(eligible(status="MANUAL REVIEW"))
        self.assertFalse(eligible(status="SENDING"))
        self.assertFalse(eligible(status="SEND STATUS UNKNOWN - CHECK GMAIL SENT"))
        self.assertFalse(eligible(recipient=""))
        self.assertFalse(eligible(message_id=""))
        self.assertFalse(eligible(thread_id=""))

    def test_dry_run_blocks_live_send_even_for_approved_row(self):
        self.assertFalse(live_send_enabled(dry_run=True))
        self.assertTrue(live_send_enabled(dry_run=False))

    def test_live_send_requires_both_explicit_approval_and_dry_run_off(self):
        self.assertFalse(live_send_enabled(True) and eligible())
        self.assertFalse(live_send_enabled(False) and eligible(permission="No"))
        self.assertTrue(live_send_enabled(False) and eligible(permission="YES"))

    def test_dry_run_defaults_on_and_only_literal_false_turns_it_off(self):
        self.assertTrue(dry_run_from_env(None))
        self.assertTrue(dry_run_from_env("true"))
        self.assertTrue(dry_run_from_env("0"))
        self.assertTrue(dry_run_from_env("not-false"))
        self.assertFalse(dry_run_from_env("false"))
        self.assertFalse(dry_run_from_env(" FALSE "))


class EnvironmentAliasTests(unittest.TestCase):
    def test_existing_render_names_resolve_to_canonical_names(self):
        aliases = {
            "MAILMATE_SPREADSHEET_ID": "GOOGLE_SHEETS_ID",
            "MAILMATE_SHEET_NAME": "GOOGLE_SHEET_NAME",
            "GOOGLE_OAUTH_CLIENT_ID": "GOOGLE_CLIENT_ID",
            "GOOGLE_OAUTH_CLIENT_SECRET": "GOOGLE_CLIENT_SECRET",
            "GOOGLE_OAUTH_REFRESH_TOKEN": "GOOGLE_REFRESH_TOKEN",
            "MAILMATE_KNOWLEDGE_PDF": "KNOWLEDGE_BASE_PATH",
        }
        for primary, alias in aliases.items():
            with self.subTest(primary=primary):
                self.assertEqual(resolve_env(primary, alias, environ={alias: "configured"}), "configured")

    def test_canonical_name_wins_when_both_are_set(self):
        self.assertEqual(
            resolve_env(
                "MAILMATE_SPREADSHEET_ID",
                "GOOGLE_SHEETS_ID",
                environ={"MAILMATE_SPREADSHEET_ID": "new", "GOOGLE_SHEETS_ID": "old"},
            ),
            "new",
        )

    def test_empty_canonical_value_falls_back_to_existing_name(self):
        self.assertEqual(
            resolve_env(
                "GOOGLE_OAUTH_CLIENT_ID",
                "GOOGLE_CLIENT_ID",
                environ={"GOOGLE_OAUTH_CLIENT_ID": "  ", "GOOGLE_CLIENT_ID": "configured"},
            ),
            "configured",
        )


class GeminiModelConfigTests(unittest.TestCase):
    def test_deprecated_generation_model_maps_to_replacement(self):
        self.assertEqual(resolve_generation_model("gemini-2.5-flash"), "gemini-3.5-flash-lite")

    def test_current_generation_model_is_preserved(self):
        self.assertEqual(resolve_generation_model("gemini-3.5-flash-lite"), "gemini-3.5-flash-lite")

    def test_embedding_model_and_dimensions_remain_unchanged(self):
        with open("mailmate.py", encoding="utf-8") as source_file:
            source = source_file.read()
        with open("MAILMATE_SETUP.md", encoding="utf-8") as docs_file:
            docs = docs_file.read()
        self.assertIn("model=self.embedding_model", source)
        self.assertIn("output_dimensionality=768", source)
        self.assertIn("`gemini-embedding-001` with 768 output", docs)


if __name__ == "__main__":
    unittest.main()
