"""요청 횟수 제한 — IPv6는 회선 하나(/64)를 한 접속자로 센다."""
from webapp import rate_limit


def test_ipv6_addresses_in_one_subnet_share_the_limit(client):
    codes = [
        client.post("/logout", headers={"CF-Connecting-IP": f"2001:db8:1:2::{i:x}"}).status_code
        for i in range(1, 62)
    ]
    assert 429 not in codes[:60] and codes[60] == 429
    # 다른 회선(/64)은 영향 없음
    assert client.post("/logout", headers={"CF-Connecting-IP": "2001:db8:1:3::1"}).status_code != 429
    rate_limit.reset()


def test_bucket_keeps_ipv4_and_tolerates_garbage():
    assert rate_limit._bucket("203.0.113.9") == "203.0.113.9"
    assert rate_limit._bucket("::ffff:203.0.113.9") == "203.0.113.9"
    assert rate_limit._bucket("2001:db8:1:2:aaaa:bbbb:cccc:dddd") == "2001:db8:1:2::/64"
    assert rate_limit._bucket("not:an:ip:" + "x" * 500) == ("not:an:ip:" + "x" * 500)[:64]
