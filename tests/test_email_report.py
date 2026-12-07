import pytest

import main
from database import db_manager
from models.listing import Listing
from notifications import email_notifier


# ---------------------------------------------------------------------------
# send_email with a fake SMTP server
# ---------------------------------------------------------------------------

class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        pass

    def starttls(self):
        pass

    def login(self, username, password):
        pass

    def send_message(self, message):
        FakeSMTP.sent.append(message)


@pytest.fixture
def smtp_env(monkeypatch):

    FakeSMTP.sent = []

    # Never read the real .env in tests.
    monkeypatch.setattr(email_notifier, "load_dotenv", lambda path=None: None)

    for key, value in {
        "SMTP_HOST": "smtp.test",
        "SMTP_PORT": "587",
        "SMTP_USERNAME": "user@test",
        "SMTP_PASSWORD": "secret",
        "EMAIL_FROM": "user@test",
        "EMAIL_TO": "user@test",
        "SMTP_USE_TLS": "True",
    }.items():
        monkeypatch.setenv(key, value)

    monkeypatch.setattr(email_notifier.smtplib, "SMTP", FakeSMTP)

    return FakeSMTP


def test_email_has_plain_text_and_html_parts(smtp_env):

    assert email_notifier.send_email(
        "Subject", "plain body", "<p>html body</p>"
    ) is True

    [message] = smtp_env.sent
    assert message["Subject"] == "Subject"
    assert message.get_body(("plain",)).get_content().strip() == "plain body"
    assert "<p>html body</p>" in message.get_body(("html",)).get_content()


def test_plain_email_without_html(smtp_env):

    email_notifier.send_email("Subject", "plain body")

    [message] = smtp_env.sent
    assert not message.is_multipart()


def test_missing_settings_raise(smtp_env, monkeypatch):

    monkeypatch.delenv("SMTP_PASSWORD")

    with pytest.raises(ValueError, match="Missing email configuration"):
        email_notifier.send_email("Subject", "body")


# ---------------------------------------------------------------------------
# main --write-report --send-email
# ---------------------------------------------------------------------------

PROFILE = {
    "rooms": "2+1",
    "furnished": True,
    "furnished_required": False,
    "budget": {"min": 20000, "max": 40000, "unfurnished_max": 35000},
    "locations": ["Pendik"],
    "transport": {"maximum_walking_minutes": 15},
    "scoring": {"price": 35, "location": 30, "transport": 20,
                "building": 10, "listing_quality": 5, "furnished": 15}
}


@pytest.fixture
def env(tmp_path, monkeypatch):

    monkeypatch.setattr(db_manager, "DB_PATH", tmp_path / "email_test.db")
    monkeypatch.setattr(main, "DATA_SOURCES", [])
    monkeypatch.setattr(main, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(main, "load_search_profile", lambda: PROFILE)

    db_manager.initialize_database()
    db_manager.save_listing(Listing(
        source="emlakjet",
        source_listing_id="1",
        title="Pendik 2+1 Daire",
        price=33000,
        district="Pendik",
        neighborhood="Kurtköy",
        room_type="2+1",
        furnished=True,
        building_age=5,
        metro_walking_minutes=5,
        listing_url="https://www.emlakjet.com/ilan/daire-1"
    ))

    calls = []
    monkeypatch.setattr(
        main, "send_email",
        lambda subject, body, html=None: calls.append((subject, body, html))
        or True
    )

    return {"reports": tmp_path / "reports", "calls": calls}


def notified_count():
    connection = db_manager.get_connection()
    try:
        return connection.execute(
            "SELECT COUNT(*) FROM notification_log"
        ).fetchone()[0]
    finally:
        connection.close()


def test_report_is_emailed_and_marked(env, capsys):

    assert main.main(["--write-report", "--send-email"]) == 0

    [(subject, body, html)] = env["calls"]
    assert subject == (
        "Istanbul Rental Scout: 1 new matching listings, "
        "0 new listings to check"
    )
    assert "Pendik 2+1 Daire" in body
    assert 'href="https://www.emlakjet.com/ilan/daire-1"' in html
    assert "Email sent." in capsys.readouterr().out
    assert notified_count() == 1


def test_nothing_new_sends_no_email(env):

    main.main(["--write-report", "--send-email"])
    main.main(["--write-report", "--send-email"])

    assert len(env["calls"]) == 1


@pytest.mark.parametrize("failure", ["returns_false", "missing_settings"])
def test_failed_email_keeps_listings_for_next_run(
    env, monkeypatch, capsys, failure
):

    def failing(subject, body, html=None):
        if failure == "missing_settings":
            raise ValueError("Missing email configuration.")
        return False

    monkeypatch.setattr(main, "send_email", failing)

    assert main.main(["--write-report", "--send-email"]) == (
        main.EXIT_EMAIL_FAILED
    )

    output = capsys.readouterr().out
    assert "EMAIL_FAILED" in output
    assert notified_count() == 0
    # The report file is still written.
    assert len(list(env["reports"].glob("rapor-*.txt"))) == 1


def test_write_report_alone_sends_no_email(env):

    assert main.main(["--write-report"]) == 0

    assert env["calls"] == []
    assert notified_count() == 1


def test_send_email_requires_write_report(env, capsys):

    assert main.main(["--send-email"]) == 2
    assert env["calls"] == []


def test_default_run_sends_no_email(env):

    assert main.main() == 0

    assert env["calls"] == []


def test_env_file_is_the_project_env_not_the_working_directory():

    from pathlib import Path

    project_root = Path(main.__file__).resolve().parents[1]

    assert email_notifier.ENV_FILE == project_root / ".env"
