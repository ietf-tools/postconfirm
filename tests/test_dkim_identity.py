from src.milter.dkim import dkim_identity, header_from_address

AR = "mx.ietf.org"
FROM = ("From", ' "A. Person" <A.Person@Example.COM>')


def ar(results):
    return ("Authentication-Results", f" mx.ietf.org; {results}")


class TestHeaderFromAddress:
    def test_display_name(self):
        assert header_from_address([FROM]) == "a.person@example.com"

    def test_encoded_display_name(self):
        assert header_from_address([("From", " =?utf-8?q?J=C3=B6rg?= <j@example.com>")]) == "j@example.com"

    def test_trailing_dot_domain(self):
        assert header_from_address([("From", " j@example.com.")]) == "j@example.com"

    def test_header_name_any_case(self):
        assert header_from_address([("FROM", " j@example.com")]) == "j@example.com"

    def test_no_from(self):
        assert header_from_address([]) is None

    def test_two_from_headers(self):
        assert header_from_address([FROM, ("From", " x@example.com")]) is None

    def test_two_mailboxes(self):
        assert header_from_address([("From", " a@example.com, b@example.com")]) is None

    def test_no_address(self):
        assert header_from_address([("From", " undisclosed")]) is None


class TestDkimIdentity:
    def test_aligned_pass(self):
        headers = [FROM, ar("dkim=pass header.d=example.com header.s=s1 header.b=abc")]
        assert dkim_identity(headers, AR) == "a.person@example.com"

    def test_feature_off(self):
        assert dkim_identity([FROM, ar("dkim=pass header.d=example.com")], "") is None

    def test_fail(self):
        assert dkim_identity([FROM, ar("dkim=fail (body hash did not verify) header.d=example.com")], AR) is None

    def test_temperror(self):
        assert dkim_identity([FROM, ar("dkim=temperror header.d=example.com")], AR) is None

    def test_rspamd_unsigned(self):
        assert dkim_identity([FROM, ar("none")], AR) is None

    def test_no_rspamd_header(self):
        assert dkim_identity([FROM], AR) is None

    def test_unaligned_domain(self):
        assert dkim_identity([FROM, ar("dkim=pass header.d=attacker.example")], AR) is None

    def test_other_authserv_id_ignored(self):
        headers = [FROM, ("Authentication-Results", " evil.example; dkim=pass header.d=example.com")]
        assert dkim_identity(headers, AR) is None

    def test_forged_beside_rspamd(self):
        headers = [FROM, ar("dkim=pass header.d=example.com"), ar("dkim=none")]
        assert dkim_identity(headers, AR) is None

    def test_two_from_headers_fall_back(self):
        headers = [FROM, ("From", " x@example.com"), ar("dkim=pass header.d=example.com")]
        assert dkim_identity(headers, AR) is None

    def test_comments_and_version(self):
        headers = [
            FROM,
            ("Authentication-Results",
             " mx.ietf.org 1; dkim=pass (2048-bit key; unprotected) header.d=example.com"),
        ]
        assert dkim_identity(headers, AR) == "a.person@example.com"

    def test_nested_comment(self):
        headers = [FROM, ar("dkim=pass (outer (inner; x) y) header.d=example.com")]
        assert dkim_identity(headers, AR) == "a.person@example.com"

    def test_quoted_domain(self):
        assert dkim_identity([FROM, ar('dkim=pass header.d="example.com"')], AR) == "a.person@example.com"

    def test_quoted_selector_cannot_add_a_domain(self):
        headers = [FROM, ar('dkim=pass header.d=attacker.example header.s="x header.d=example.com" header.b=abc')]
        assert dkim_identity(headers, AR) is None

    def test_quoted_domain_with_space_is_not_split(self):
        headers = [FROM, ar('dkim=pass header.d="example.com header.d=x.attacker.example"')]
        assert dkim_identity(headers, AR) is None

    def test_only_first_domain_of_a_result_counts(self):
        headers = [FROM, ar("dkim=pass header.d=attacker.example header.s=x header.d=example.com")]
        assert dkim_identity(headers, AR) is None

    def test_escaped_quote_in_selector(self):
        headers = [FROM, ar(r'dkim=pass header.d=attacker.example header.s="a\" header.d=example.com"')]
        assert dkim_identity(headers, AR) is None

    def test_domain_must_be_a_hostname(self):
        headers = [FROM, ar('dkim=pass header.d="example.com;"')]
        assert dkim_identity(headers, AR) is None

    def test_one_pass_among_several(self):
        headers = [
            FROM,
            ar("dkim=fail header.d=example.com; dkim=pass header.d=example.com; spf=pass smtp.mailfrom=b@x.example"),
        ]
        assert dkim_identity(headers, AR) == "a.person@example.com"

    def test_folded_header(self):
        headers = [FROM, ("Authentication-Results", " mx.ietf.org;\r\n\tdkim=pass\r\n header.d=example.com")]
        assert dkim_identity(headers, AR) == "a.person@example.com"

    def test_relaxed_parent(self):
        headers = [("From", " x@lists.example.com"), ar("dkim=pass header.d=example.com")]
        assert dkim_identity(headers, AR, "relaxed") == "x@lists.example.com"

    def test_strict_rejects_parent(self):
        headers = [("From", " x@lists.example.com"), ar("dkim=pass header.d=example.com")]
        assert dkim_identity(headers, AR) is None

    def test_relaxed_label_boundary(self):
        headers = [("From", " x@badexample.com"), ar("dkim=pass header.d=example.com")]
        assert dkim_identity(headers, AR, "relaxed") is None

    def test_relaxed_single_label_d(self):
        headers = [("From", " x@example.com"), ar("dkim=pass header.d=com")]
        assert dkim_identity(headers, AR, "relaxed") is None

    def test_authserv_id_case_insensitive(self):
        headers = [FROM, ("Authentication-Results", " MX.IETF.ORG; dkim=pass header.d=example.com")]
        assert dkim_identity(headers, AR) == "a.person@example.com"
