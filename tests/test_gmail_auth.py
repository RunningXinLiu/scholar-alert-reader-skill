import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scholar_alert_reader import core


class FakeRefreshError(Exception):
    pass


class GmailAuthTests(unittest.TestCase):
    def test_interactive_auth_falls_back_when_refresh_token_is_revoked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            credentials_file = root / "credentials.json"
            credentials_file.write_text("{}", encoding="utf-8")
            token_file = root / "token.json"
            token_file.write_text("{}", encoding="utf-8")

            expired = mock.Mock(valid=False, expired=True, refresh_token="revoked")
            expired.refresh.side_effect = FakeRefreshError("invalid_grant")
            credentials = mock.Mock()
            credentials.from_authorized_user_file.return_value = expired

            fresh = mock.Mock(valid=True)
            fresh.to_json.return_value = '{"token":"fresh"}'
            flow = mock.Mock()
            flow.run_local_server.return_value = fresh
            installed_app_flow = mock.Mock()
            installed_app_flow.from_client_secrets_file.return_value = flow
            build = mock.Mock(return_value="gmail-service")

            dependencies = (mock.Mock(), credentials, installed_app_flow, FakeRefreshError, build, mock.Mock(), mock.Mock())
            with mock.patch.object(core, "import_gmail_dependencies", return_value=dependencies):
                service = core.gmail_service(credentials_file, token_file, allow_auth=True)

            self.assertEqual(service, "gmail-service")
            flow.run_local_server.assert_called_once_with(port=0)
            self.assertEqual(token_file.read_text(encoding="utf-8"), '{"token":"fresh"}')

    def test_automation_does_not_open_browser_when_refresh_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            credentials_file = root / "credentials.json"
            credentials_file.write_text("{}", encoding="utf-8")
            token_file = root / "token.json"
            token_file.write_text("{}", encoding="utf-8")

            expired = mock.Mock(valid=False, expired=True, refresh_token="revoked")
            expired.refresh.side_effect = FakeRefreshError("invalid_grant")
            credentials = mock.Mock()
            credentials.from_authorized_user_file.return_value = expired
            installed_app_flow = mock.Mock()

            dependencies = (mock.Mock(), credentials, installed_app_flow, FakeRefreshError, mock.Mock(), mock.Mock(), mock.Mock())
            with mock.patch.object(core, "import_gmail_dependencies", return_value=dependencies):
                with self.assertRaises(FakeRefreshError):
                    core.gmail_service(credentials_file, token_file, allow_auth=False)

            installed_app_flow.from_client_secrets_file.assert_not_called()


if __name__ == "__main__":
    unittest.main()
