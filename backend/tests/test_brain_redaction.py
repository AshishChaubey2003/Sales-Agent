"""Purane messages ki PII safai (app/brain/redaction.py): pure unit tests.

Saare naam/email/phone nakli hain. Naam ki pehchaan heuristic hai: jo pakda nahi jaata
wo bhi yahan likha hai (limitations), taaki koi jhootha bharosa na bane.
"""

import time

import pytest

from app.brain import leads
from app.brain.redaction import (
    NAME_PLACEHOLDER,
    REDACTED,
    find_names,
    redact_contact,
    redact_history,
    redact_names,
)


def clean(text: str) -> str:
    return redact_history(text, find_names(text))


# ---------------- naam: self-introduction ----------------------------------------
@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("My name is Ashish Kumar", {"Ashish", "Kumar"}),
        ("my name's Priya Nair.", {"Priya", "Nair"}),
        ("I am Priya Nair", {"Priya", "Nair"}),
        ("I'm Priya, call me", {"Priya"}),
        ("I’m Priya", {"Priya"}),  # curly apostrophe
        ("This is Anil Verma speaking", {"Anil", "Verma"}),
        ("call me Meena", {"Meena"}),
        ("Name: Ravi Sharma", {"Ravi", "Sharma"}),
        ("name:Ravi", {"Ravi"}),
        ("MY NAME IS RAVI SHARMA", {"RAVI", "SHARMA"}),
        # Hinglish
        ("Mera naam Ravi Sharma hai", {"Ravi", "Sharma"}),
        ("mera name Anil hai", {"Anil"}),
        ("meri naam Meena hai", {"Meena"}),
        ("Main Ravi Sharma hoon", {"Ravi", "Sharma"}),
        ("mai Anil hu, chair chahiye", {"Anil"}),
        ("naam: Meena Gupta", {"Meena", "Gupta"}),
        ("Mera naam Ravi hai aur main Pune se hoon", {"Ravi"}),
    ],
)
def test_names_are_found_from_self_introductions(text: str, names: set[str]) -> None:
    assert find_names(text) == names


def test_name_in_an_email_sentence_is_removed_with_the_email() -> None:
    text = (
        "My name is Ashish Kumar and my email is ashish@example.com. Please contact me."
    )
    out = clean(text)
    assert "Ashish" not in out and "Kumar" not in out and "ashish@" not in out
    assert out == (
        f"My name is {NAME_PLACEHOLDER} {NAME_PLACEHOLDER} and my email is "
        f"{REDACTED}. Please contact me."
    )


def test_display_name_before_an_angle_bracket_email() -> None:
    text = "Reach Ravi Sharma <ravi@example.com> today"
    assert find_names(text) == {"Ravi", "Sharma"}  # sirf akhri do tukde
    assert clean(text) == (
        f"Reach {NAME_PLACEHOLDER} {NAME_PLACEHOLDER} <{REDACTED}> today"
    )


def test_name_repeated_in_later_messages_is_redacted_everywhere() -> None:
    history = [
        "Hi, mera naam Ravi Sharma hai",
        "Thanks Ravi, how can we help?",
        "Ravi here again, is the oak chair in stock? - RAVI",
    ]
    names = set().union(*(find_names(h) for h in history))
    out = [redact_history(h, names) for h in history]
    assert all("Ravi" not in o and "RAVI" not in o and "Sharma" not in o for o in out)
    assert out[1] == f"Thanks {NAME_PLACEHOLDER}, how can we help?"
    assert "oak chair in stock" in out[2]


@pytest.mark.parametrize(
    "text",
    [
        "My  name\tis\u00a0Ravi,  Sharma sir",
        "my name is   Ravi\u00a0Sharma",
        "MERA   NAAM Ravi hai",
        "Name :  Ravi",
    ],
)
def test_odd_whitespace_and_punctuation_around_names(text: str) -> None:
    names = find_names(text)
    out = redact_history(text, names)
    assert "Ravi" not in out
    assert NAME_PLACEHOLDER in out


def test_only_self_introduced_names_are_removed_when_many_people_appear() -> None:
    text = "I am Ravi Sharma. My colleague Anil Verma and my wife Meena will call too."
    out = clean(text)
    assert "Ravi" not in out and "Sharma" not in out
    # Teesre vyakti ke naam pakde nahi jaate (limitation): inhe dhundna andaza hota
    assert "Anil Verma" in out and "Meena" in out


@pytest.mark.parametrize(
    "text",
    [
        "I am Interested in the Oak Chair from Mumbai",
        "I'm Looking for a Sofa",
        "I am Sure about the Delivery Date",
        "This is Great, send the Catalogue",
        "Call me Monday morning or Friday",
        "Is the Oak Chair available in Delhi?",
        "Sale on Monday at the Mumbai Store",
        "I am from Pune and I will call tomorrow",
        "I am interested",
        "i am looking for a table",
        "My name is",
        "name is Not available",
    ],
)
def test_ambiguous_capitalised_words_are_not_blindly_removed(text: str) -> None:
    assert find_names(text) == set()
    assert redact_history(text, find_names(text)) == text


def test_name_that_is_also_a_common_word_only_matches_the_capitalised_form() -> None:
    names = find_names("I'm Will")
    assert names == {"Will"}
    out = redact_names("I will call. Will you reply? WILL!", names)
    assert out.startswith("I will call.")  # lowercase 'will' safe
    assert "Will you" not in out  # Titlecase form hat jaata hai (documented trade-off)


def test_names_stop_at_connectors_and_at_most_three_tokens() -> None:
    assert find_names("I am Ravi from Pune") == {"Ravi"}
    assert find_names("My name is Ravi Kumar Sharma Verma Gupta") == {
        "Ravi",
        "Kumar",
        "Sharma",
    }
    assert find_names("Mera naam Ravi aur Meena hai") == {"Ravi"}


# ---------------- limitations (jo pakda NAHI jaata) ---
@pytest.mark.parametrize(
    "text",
    [
        "my name is ravi sharma",  # lowercase
        "मेरा नाम रवि शर्मा है",  # Devanagari
        "Regards, Ravi Sharma",  # bina intro
        "Ravi Sharma wants a quote",  # bina intro
        "call Ravi on his phone",  # teesra vyakti / bina pattern
    ],
)
def test_known_limitations_are_not_detected(text: str) -> None:
    assert find_names(text) == set()
    assert (
        redact_history(text, set()) == text
    )  # sirf aisa hi hona chahiye; jhootha daawa nahi


# ---------------- email / phone ---
@pytest.mark.parametrize(
    "text",
    [
        "mail ravi@example.com please",
        "mail ravi.kumar+tag@sub.example.co.in!",
        "RAVI@EXAMPLE.COM",
        "ravi_k-1@mail-server.example.org,thanks",
        "first.last@example.io.",
        "ravi @ example.com ok",
        "ravi@example.com and meena@example.org",
        "ravi (at) example (dot) com",
        "ravi[at]example[dot]com",
        "ravi @ example . com ok",
    ],
)
def test_email_formats_are_redacted(text: str) -> None:
    out = redact_contact(text)
    assert REDACTED in out
    assert "@" not in out and "example" not in out.lower()
    assert "(at)" not in out and "[at]" not in out and "dot" not in out


def test_sentence_punctuation_after_email_is_preserved() -> None:
    assert redact_contact("write to a@b.com. Then call.") == (
        f"write to {REDACTED}. Then call."
    )
    assert redact_contact("see a@b.com, ok") == f"see {REDACTED}, ok"
    assert redact_contact("(a@b.com)") == f"({REDACTED})"


@pytest.mark.parametrize(
    "text",
    [
        "+91 98765 43210",
        "+91-98765-43210",
        "(+91) 98765-43210",
        "098765 43210",
        "9876543210",
        "+353 87 123 4567",
        "+1 (415) 555-0132",
        "9 8 7 6 5 4 3 2 1 0",
        "+44.20.7946.0958",
        "फोन ९८७६५४३२१०",
    ],
)
def test_phone_formats_are_redacted(text: str) -> None:
    out = redact_contact(f"call me on {text} today")
    assert REDACTED in out
    assert not any(ch.isdigit() for ch in out)
    assert out.startswith("call me on") and out.endswith("today")


def test_repeated_contact_details_are_all_redacted() -> None:
    text = "a@b.com, a@b.com, 98765 43210 / 98765 43210, A@B.COM"
    out = redact_contact(text)
    assert "@" not in out and not any(ch.isdigit() for ch in out)
    assert out.count(REDACTED) == 5


@pytest.mark.parametrize(
    "text",
    [
        "order 12345",
        "ravi@",
        "@example.com",
        "ravi at example dot com",  # plain words: jaan boojh kar nahi (limitation)
        "version 1.2.3 and room 4B",
        "I need 3 chairs and 2 tables by 10.30",
        "see 5 . 6 items",
        "price is 1,299.50 only",
    ],
)
def test_malformed_or_ordinary_text_is_left_alone(text: str) -> None:
    assert redact_contact(text) == text


def test_leads_redact_contact_is_the_same_function() -> None:
    sample = "mail ravi@example.com or call +91 98765 43210 about 2 chairs"
    assert leads.redact_contact(sample) == redact_contact(sample)
    assert "chairs" in leads.redact_contact(sample)


# ---------------- normal baatcheet samajh aani chahiye ---
def test_normal_conversation_stays_understandable() -> None:
    text = "I want 2 oak chairs delivered to Mumbai by Friday, what is the price?"
    assert clean(text) == text
    hinglish = "Mujhe 2 chair chahiye, kitne ka hai? Delivery Pune me hogi?"
    assert clean(hinglish) == hinglish


def test_redact_names_handles_no_names_and_regex_metacharacters() -> None:
    assert redact_names("hello", []) == "hello"
    # metacharacter wale naam literal maane jaate hain (regex error nahi)
    assert redact_names("a.b (c) hello", {"a.b", "(c)"}) == (
        f"{NAME_PLACEHOLDER} {NAME_PLACEHOLDER} hello"
    )
    assert redact_names("axb hello", {"a.b"}) == "axb hello"
    assert redact_names("O'Neil is here", {"O'Neil"}) == f"{NAME_PLACEHOLDER} is here"


# ---------------- hostile input: tez rehna chahiye ---
@pytest.mark.parametrize(
    "payload",
    [
        "a" * 50_000,
        "1 " * 25_000,
        "@" * 50_000,
        "a@" * 25_000,
        "(" * 50_000,
        "1" + " " * 50_000 + "x",
        ("My name is " + "Ravi " * 5_000),
        "a.b" * 20_000,
        "ravi @ " + "example . " * 5_000,
    ],
)
def test_hostile_input_is_processed_quickly_and_does_not_raise(payload: str) -> None:
    started = time.monotonic()
    clean(payload)
    assert time.monotonic() - started < 3.0
