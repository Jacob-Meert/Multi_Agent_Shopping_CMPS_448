import json

import httpx
import pytest

from fashion.providers.images import ImageSearchError
from fashion.providers.serper import SerperImageSearch


def result(name, host="blog.test"):
    return {"title": name, "imageUrl": f"https://img.test/{name}.jpg", "link": f"https://{host}/{name}",
            "thumbnailUrl": f"https://thumbs.test/{name}"}


def search(handler):
    return SerperImageSearch("secret", httpx.Client(transport=httpx.MockTransport(handler)))


def test_pages_until_enough_and_skips_seen_social_and_unsafe_results():
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append((request.headers["X-API-KEY"], body))
        if body["page"] == 1:
            return httpx.Response(200, json={"images": [
                result("seen"), result("pin", "www.pinterest.com"), result("pin2", "pinterest.co.uk"),
                {**result("cdn"), "imageUrl": "https://i.pinimg.com/a.jpg"},
                {**result("script"), "link": "javascript:alert(1)"}, result("ig", "www.instagram.com"), result("tt", "www.tiktok.com"), result("fb", "m.facebook.com"),
                {**result("look"), "imageUrl": "https://lookaside.fbsbx.com/a.jpg"}, {"title": "no image"}, "junk",
                {**result("a"), "thumbnailUrl": "javascript:x"}]})
        return httpx.Response(200, json={"images": [result(name) for name in "abcdefghijkl"]})

    found = search(handler).search("olive aesthetic clothing outfit", {"https://img.test/seen.jpg"})
    assert [image.caption for image in found] == list("abcdefghijkl")
    assert found[0].thumbnail_url == "" and found[1].source_url == "https://blog.test/b"
    assert [body["page"] for _, body in requests] == [1, 2]
    assert requests[0] == ("secret", {"q": "olive aesthetic clothing outfit -site:pinterest.com -site:instagram.com "
                                           "-site:tiktok.com -site:facebook.com", "page": 1})


@pytest.mark.parametrize("response", [
    httpx.Response(403, json={"message": "Unauthorized."}), httpx.Response(200, text="not json"),
    httpx.Response(200, json=[]),
])
def test_failures_are_reported_without_the_key(response):
    with pytest.raises(ImageSearchError) as error:
        search(lambda request: response).search("olive", set())
    assert "secret" not in str(error.value)


def test_plain_http_images_are_requested_over_https():
    def handler(request):
        return httpx.Response(200, json={"images": [{**result("a"), "imageUrl": "http://img.test/a.jpg"}]})

    assert search(handler).search("q", set())[0].image_url == "https://img.test/a.jpg"
