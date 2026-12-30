"""DKIM allow-check used by the inbox poller before dispatching to agents."""

from alfred.inbox.poller import dkim_passes_for_domain

ICLOUD_PASS = (
    "mx05.mail.icloud.com; "
    "dkim=pass header.d=icloud.com header.s=1a1hai header.b=abcd1234; "
    "spf=pass smtp.mailfrom=alice@icloud.com"
)


def test_exact_domain_pass() -> None:
    assert dkim_passes_for_domain([ICLOUD_PASS], "icloud.com") is True


def test_subdomain_inherits_parent() -> None:
    assert dkim_passes_for_domain([ICLOUD_PASS], "foo.icloud.com") is True


def test_wrong_domain_rejected() -> None:
    assert dkim_passes_for_domain([ICLOUD_PASS], "evil.com") is False


def test_dkim_fail_rejected() -> None:
    header = "mx.example; dkim=fail header.d=icloud.com"
    assert dkim_passes_for_domain([header], "icloud.com") is False


def test_dkim_neutral_rejected() -> None:
    header = "mx.example; dkim=neutral header.d=icloud.com"
    assert dkim_passes_for_domain([header], "icloud.com") is False


def test_empty_headers_fail_closed() -> None:
    assert dkim_passes_for_domain([], "icloud.com") is False
    assert dkim_passes_for_domain([""], "icloud.com") is False


def test_multiple_results_one_passes() -> None:
    bad = "mx.a; dkim=fail header.d=spammer.com"
    good = "mx.b; dkim=pass header.d=icloud.com"
    assert dkim_passes_for_domain([bad, good], "icloud.com") is True


def test_pass_without_header_d_rejected() -> None:
    # A `dkim=pass` with no header.d= can't be tied to the claimed sender.
    header = "mx.example; dkim=pass"
    assert dkim_passes_for_domain([header], "icloud.com") is False


def test_case_insensitive() -> None:
    header = "mx; DKIM=PASS Header.D=Icloud.Com"
    assert dkim_passes_for_domain([header], "ICLOUD.COM") is True
