"""Codes, tries, tokens and phones, with a clock that only moves when told to."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest

from mediasift.web import auth
from mediasift.web.auth import CodeVoided, Pairing, phone_name, plain_code
from mediasift.web.errors import Refused
from tests.web.support import IPHONE, Clock


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def pairing(clock: Clock) -> Pairing:
    return Pairing(clock=clock)


def refusal(call: Callable[[], Any]) -> str:
    with pytest.raises(Refused) as caught:
        call()
    return caught.value.code


def attempt(pairing: Pairing, code: str) -> str:
    return pairing.pair(code, name="Phone", address="127.0.0.1")[0]


def wrong(code: str) -> str:
    """A code of the right form that is not ``code``."""
    return ("2" if code[0] != "2" else "3") + code[1:]


def test_a_code_has_eight_characters_that_cannot_be_mistaken(pairing: Pairing) -> None:
    assert len(set(auth.ALPHABET)) == 32 and not set(auth.ALPHABET) & set("01IO")
    codes = {pairing.new_code()[0] for _ in range(200)}
    assert len(codes) == 200
    for code in codes:
        assert len(code) == 9 and code[4] == "-" and set(code) <= {*auth.ALPHABET, "-"}


def test_every_character_is_as_likely_as_any_other(clock: Clock) -> None:
    every = Pairing(clock=clock, random_bytes=lambda count: bytes(range(start, start + count)))
    seen: Counter[str] = Counter()
    for start in range(0, 256, 8):  # noqa: B007 - read by the function above
        seen.update(every.new_code()[0].replace("-", ""))
    assert set(seen.values()) == {8} and len(seen) == 32


@pytest.mark.parametrize(
    "typed",
    [str, str.lower, lambda c: c.replace("-", ""), lambda c: f" {c[:2]} {c[2:].lower()}\n"],
)
def test_case_dashes_and_spaces_do_not_matter(pairing: Pairing, typed: Any) -> None:
    assert len(attempt(pairing, typed(pairing.new_code()[0]))) == 64


def test_a_code_pairs_one_phone(pairing: Pairing) -> None:
    code, seconds = pairing.new_code()
    assert seconds == 300 and pairing.code() == (code, 300)
    attempt(pairing, code)
    assert pairing.code() is None
    assert refusal(lambda: attempt(pairing, code)) == "code_void"
    assert len(pairing.phones()) == 1


def test_a_code_is_good_for_five_minutes(pairing: Pairing, clock: Clock) -> None:
    code, _ = pairing.new_code()
    clock.time += 299
    assert pairing.code() == (code, 1)
    clock.time += 1
    assert pairing.code() is None
    assert refusal(lambda: attempt(pairing, code)) == "code_void"
    late, _ = pairing.new_code()
    clock.time += 299
    attempt(pairing, late)


def test_a_new_code_makes_the_earlier_one_void(pairing: Pairing) -> None:
    first, second = pairing.new_code()[0], pairing.new_code()[0]
    assert refusal(lambda: attempt(pairing, first)) == "wrong_code"
    attempt(pairing, second)


def test_the_fifth_wrong_try_makes_a_code_void(pairing: Pairing) -> None:
    code, _ = pairing.new_code()
    for _ in range(4):
        assert refusal(lambda: attempt(pairing, wrong(code))) == "wrong_code"
    assert pairing.code() is not None
    with pytest.raises(CodeVoided):
        attempt(pairing, wrong(code))
    assert pairing.code() is None
    assert refusal(lambda: attempt(pairing, code)) == "code_void"
    assert pairing.phones() == ()


def test_the_fifth_try_may_be_the_right_one(pairing: Pairing) -> None:
    code, _ = pairing.new_code()
    for _ in range(4):
        refusal(lambda: attempt(pairing, wrong(code)))
    attempt(pairing, code)


@pytest.mark.parametrize("odd", ["", "-", "K7MP", "\ud800", "ı" * 8, "²" * 8, "A" * 60_000, "\0"])
def test_odd_codes_are_wrong_codes(pairing: Pairing, odd: str) -> None:
    pairing.new_code()
    assert refusal(lambda: attempt(pairing, odd)) == "wrong_code"


def at_once(count: int, work: Callable[[], str]) -> Counter[str]:
    """``work`` on many threads that begin together, and how often each answer came."""
    gate, lock = threading.Barrier(count), threading.Lock()
    answers: Counter[str] = Counter()

    def run() -> None:
        gate.wait()
        try:
            answer = "paired" if work() else ""
        except Refused as refused:
            answer = type(refused).__name__ if isinstance(refused, CodeVoided) else refused.code
        with lock:
            answers[answer] += 1

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return answers


def test_five_tries_are_five_tries_from_many_threads(pairing: Pairing) -> None:
    code, _ = pairing.new_code()
    answers = at_once(20, lambda: attempt(pairing, wrong(code)))
    assert answers == {"wrong_code": 4, "CodeVoided": 1, "code_void": 15}


def test_only_one_of_many_threads_can_use_a_code(pairing: Pairing) -> None:
    code, _ = pairing.new_code()
    assert at_once(20, lambda: attempt(pairing, code)) == {"paired": 1, "code_void": 19}
    assert len(pairing.phones()) == 1


def test_tries_are_limited_in_time_over_all_codes(pairing: Pairing, clock: Clock) -> None:
    for _ in range(2):
        code, _ = pairing.new_code()
        for _ in range(5):
            refusal(lambda c=code: attempt(pairing, wrong(c)))  # type: ignore[misc]
    code, _ = pairing.new_code()
    assert refusal(lambda: attempt(pairing, code)) == "too_many"  # the right one is not told
    assert refusal(lambda: attempt(pairing, wrong(code))) == "too_many"
    clock.time += 59
    assert refusal(lambda: attempt(pairing, code)) == "too_many"
    clock.time += 1
    attempt(pairing, code)


def test_tries_without_a_code_are_not_remembered(pairing: Pairing) -> None:
    for number in range(1000):
        assert refusal(lambda n=number: attempt(pairing, f"{n}")) == "code_void"  # type: ignore[misc]
    attempt(pairing, pairing.new_code()[0])


def test_the_memory_of_tries_does_not_grow(pairing: Pairing, clock: Clock) -> None:
    for _ in range(500):
        clock.time += 61
        code, _ = pairing.new_code()
        refusal(lambda c=code: attempt(pairing, wrong(c)))  # type: ignore[misc]
    assert len(pairing._tries) == auth.TRIES


def test_a_clock_that_goes_back_prolongs_nothing(pairing: Pairing, clock: Clock) -> None:
    code, _ = pairing.new_code()
    clock.time += 299
    assert pairing.code() is not None
    clock.time -= 10_000
    assert pairing.code() == (code, 1)
    clock.time += 10_001
    assert pairing.code() is None


# --- tokens and phones ------------------------------------------------------------------


def paired(pairing: Pairing, name: str = "Phone") -> str:
    return pairing.pair(pairing.new_code()[0], name=name, address="10.0.0.5")[0]


def test_only_the_digest_of_a_token_is_kept(pairing: Pairing) -> None:
    token = paired(pairing)
    session = pairing.session(token, "10.0.0.5")
    assert session is not None
    kept = repr([vars(pairing), session.phone, list(pairing._sessions)])
    assert token not in kept and bytes.fromhex(token) not in b"".join(pairing._sessions)
    assert session.phone.id not in token


def test_other_tokens_are_nobody(pairing: Pairing) -> None:
    token = paired(pairing)
    for other in ("", token[:-1], token.upper(), token + "0", "0" * 64, "\ud800"):
        assert pairing.session(other, "10.0.0.5") is None


def test_a_phone_is_forgotten_after_two_hours_without_use(pairing: Pairing, clock: Clock) -> None:
    token = paired(pairing)
    clock.time += 7199
    session = pairing.session(token, "10.0.0.5")
    assert session is not None
    clock.time += 7199
    assert pairing.is_paired(session)
    clock.time += 1  # looking whether it is paired was no use of it
    assert not pairing.is_paired(session)
    assert pairing.phones() == () and pairing.session(token, "10.0.0.5") is None


def test_a_phone_is_forgotten_after_twelve_hours_whatever_it_does(
    pairing: Pairing, clock: Clock
) -> None:
    token = paired(pairing)
    for _ in range(11):
        clock.time += 3600
        assert pairing.session(token, "10.0.0.5") is not None
    clock.time += 3599
    assert pairing.session(token, "10.0.0.5") is not None
    clock.time += 1
    assert pairing.session(token, "10.0.0.5") is None


def test_forgetting_one_phone_leaves_the_others(pairing: Pairing) -> None:
    first, second = paired(pairing, "a"), paired(pairing, "b")
    one, two = pairing.phones()
    assert (one.name, two.name) == ("a", "b") and one.id != two.id
    assert pairing.forget(one.id) and not pairing.forget(one.id) and not pairing.forget("")
    assert pairing.session(first, "10.0.0.5") is None
    assert pairing.session(second, "10.0.0.5") is not None
    assert [(p.name, p.address) for p in pairing.phones()] == [("b", "10.0.0.5")]


def test_a_copied_token_is_worth_nothing_at_another_address(pairing: Pairing, clock: Clock) -> None:
    token = paired(pairing)
    clock.time += 3600
    assert pairing.session(token, "10.0.0.6") is None
    assert pairing.idle_seconds() == 3600  # nor does it keep the phone paired
    assert pairing.session(token, "10.0.0.5") is not None


def test_idle_seconds_count_from_the_last_paired_request(pairing: Pairing, clock: Clock) -> None:
    clock.time += 5
    assert pairing.idle_seconds() == 5
    token = paired(pairing)
    assert pairing.idle_seconds() == 0
    clock.time += 7
    pairing.session("nobody", "10.0.0.5")
    pairing.phones()
    assert pairing.idle_seconds() == 7
    pairing.session(token, "10.0.0.5")
    assert pairing.idle_seconds() == 0


@pytest.mark.parametrize(
    ("agent", "name"),
    [
        (IPHONE, "iPhone"),
        ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/143 Mobile", "Android"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "Mac"),
        ("curl/8.5.0", "curl/8.5.0"),
        ("<script>alert(1)</script>", "script alert 1 /script"),
        ("هاتف\u202e", "Phone"),
        ("", "Phone"),
        ("x" * 5000, "x" * 40),
    ],
)
def test_phone_names_are_short_and_harmless(agent: str, name: str) -> None:
    assert phone_name(agent) == name


def test_plain_code() -> None:
    assert plain_code(" k7mp—4xq2-") == "K7MP—4XQ2"  # only the dash the code is shown with
