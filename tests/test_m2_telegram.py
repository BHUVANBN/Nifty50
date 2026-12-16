from datetime import datetime

import pytest

from niftybot.clock import FakeClock
from niftybot.notifier import templates as T
from niftybot.notifier.router import CommandRouter, Incoming
from niftybot.notifier.telegram import FakeTransport, Notifier, TelegramPoller
from niftybot.runtime import Controller

OWNER = 111


def make(settings, when=datetime(2026, 12, 19, 10, 0)):  # Saturday: outside market hours
    clock = FakeClock(when)
    ctl = Controller(settings, clock)
    logins = []
    ctl.on_login = lambda code: logins.append(code) or code == "123456"
    router = CommandRouter(settings.secrets.telegram_owner_chat_id, ctl,
                           settings.secrets.confirm_word.get_secret_value(),
                           settings.risk_confirm_above, settings.max_risk_per_trade)
    t = FakeTransport()
    return ctl, router, t, TelegramPoller(t, router), logins


async def test_status_replies_to_owner(settings):
    ctl, _, t, poller, _ = make(settings)
    t.inbox.append((1, Incoming(OWNER, 10, "/status")))
    await poller.poll_once()
    assert len(t.sent) == 1
    chat, text = t.sent[0]
    assert chat == OWNER and "Mode: PAPER" in text and "RUNNING" in text


async def test_other_chat_ignored_and_logged(settings, capsys):
    _, _, t, poller, _ = make(settings)
    t.inbox.append((1, Incoming(999, 10, "/status")))
    t.inbox.append((2, Incoming(999, 11, "/kill")))
    await poller.poll_once()
    assert t.sent == [] and t.deleted == []
    assert "ignored_message_from_unknown_chat" in capsys.readouterr().out


async def test_totp_intake_logs_in_deletes_and_never_logs_code(settings, capsys):
    ctl, _, t, poller, logins = make(settings)
    ctl.expecting_totp = True
    t.inbox.append((1, Incoming(OWNER, 42, "123456")))
    await poller.poll_once()
    assert logins == ["123456"]
    assert (OWNER, 42) in t.deleted
    assert t.sent[-1][1] == "Logged in."
    assert ctl.expecting_totp is False
    assert "123456" not in capsys.readouterr().out


async def test_totp_not_expected_is_deleted_not_used(settings):
    ctl, _, t, poller, logins = make(settings)
    t.inbox.append((1, Incoming(OWNER, 42, "654321")))
    await poller.poll_once()
    assert logins == [] and (OWNER, 42) in t.deleted


async def test_failed_login_keeps_expecting(settings):
    ctl, _, t, poller, _ = make(settings)
    ctl.expecting_totp = True
    t.inbox.append((1, Incoming(OWNER, 1, "000000")))
    await poller.poll_once()
    assert ctl.expecting_totp and "failed" in t.sent[-1][1]


def test_go_live_refused_without_gates_and_wrong_word(settings):
    ctl, router, *_ = make(settings)
    assert "confirmation word" in router.handle(Incoming(OWNER, 1, "/go-live t4_futures")).text
    assert "wrong" in router.handle(Incoming(OWNER, 2, "nope")).text
    router.handle(Incoming(OWNER, 3, "/go-live t4_futures"))
    r = router.handle(Incoming(OWNER, 4, "banana"))
    assert "Refused" in r.text and r.delete_incoming
    assert ctl.state.mode == "paper" and not ctl.state.live_sleeves


def test_risk_rules(settings):
    ctl, router, *_ = make(settings)
    assert "capped" in router.handle(Incoming(OWNER, 1, "/risk 2")).text
    assert "confirmation" in router.handle(Incoming(OWNER, 2, "/risk 0.8")).text
    assert "Risk per trade set" in router.handle(Incoming(OWNER, 3, "banana")).text
    assert ctl.state.risk_overrides["t4_futures"] == 0.005  # intraday never above its config
    assert "once a week" in router.handle(Incoming(OWNER, 4, "/risk 0.3")).text


def test_risk_refused_in_market_hours(settings):
    ctl, router, *_ = make(settings, datetime(2026, 12, 16, 11, 0))
    assert "outside market hours" in router.handle(Incoming(OWNER, 1, "/risk 0.3")).text


def test_risk_never_rises_after_losses(settings):
    ctl, router, *_ = make(settings)
    ctl.state.risk_overrides = {k: 0.002 for k in settings.sleeves}
    ctl.week_pnl_provider = lambda: -500.0
    assert "never rises" in router.handle(Incoming(OWNER, 1, "/risk 0.4")).text


def test_pause_resume_and_halt_lock(settings):
    from datetime import date
    ctl, router, *_ = make(settings)
    router.handle(Incoming(OWNER, 1, "/pause"))
    assert not ctl.state.entries_allowed
    ctl.halt("weekly loss limit", date(2026, 12, 21))
    assert "Cannot resume" in router.handle(Incoming(OWNER, 2, "/resume")).text
    ctl.clock.set(datetime(2026, 12, 21, 8, 50))
    assert "Resumed" in router.handle(Incoming(OWNER, 3, "/resume")).text
    assert ctl.state.entries_allowed


def test_trade_template_matches_spec_example():
    a = T.TradeAlert(paper=True, instrument="NIFTY DEC FUT", strategy="trend_orb",
                     strategy_note="P(trend) 0.68", side="BUY", qty=65, filled=65,
                     entry=25840, stop=25790, target=25915, point_value=1, rr=1.5,
                     risk_pct=0.005, ev=795, p_win=0.52, costs=180, order_id="2612...",
                     mc_target=0.55, mc_stop=0.37, mc_open=0.08)
    msg = T.trade_placed(a)
    assert msg.startswith("[PAPER] TRADE PLACED — NIFTY DEC FUT")
    assert "Stop: 25,790 (-50 pts = -₹3,250)" in msg
    assert "Target: 25,915 (+75 pts = +₹4,875)" in msg
    assert "Expected value: +₹795" in msg
    assert "target first 55% | stop first 37% | open 8%" in msg


async def test_notifier_swallows_errors(settings):
    class Bad(FakeTransport):
        async def send(self, chat_id, text):
            raise RuntimeError("network")
    await Notifier(Bad(), OWNER).send("hi")  # must not raise


@pytest.mark.parametrize("cmd", ["/report day", "/report week", "/positions", "/paper", "/xyz"])
def test_misc_commands_reply(settings, cmd):
    _, router, *_ = make(settings)
    assert router.handle(Incoming(OWNER, 1, cmd)).text
