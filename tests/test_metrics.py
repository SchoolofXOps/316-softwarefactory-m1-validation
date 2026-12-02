"""The /metrics endpoint: what the canary analysis and the rollout watcher count.

One counter, courseflow_http_requests_total, by method, route template and status. Routes are
templates (`/api/workshops/{workshop_id}`), never raw paths, so a scan of random URLs cannot
create a new series per URL. /metrics and /healthz are not counted: the scraper and the probes
would otherwise make a failing release look healthy.
"""

import re

LINE = re.compile(r"^courseflow_http_requests_total\{(?P<labels>.*)\} (?P<value>[0-9.e+]+)$")


def samples(text):
    found = {}
    for line in text.splitlines():
        match = LINE.match(line)
        if match:
            labels = dict(re.findall(r'(\w+)="([^"]*)"', match["labels"]))
            key = (labels["method"], labels["route"], labels["status"])
            found[key] = float(match["value"])
    return found


async def test_metrics_is_prometheus_text_with_type_and_help(client):
    r = await client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert "# HELP courseflow_http_requests_total " in r.text
    assert "# TYPE courseflow_http_requests_total counter" in r.text


async def test_requests_are_counted_by_route_template_and_status(client):
    await client.get("/api/workshops")
    await client.get("/api/workshops")
    await client.get("/api/workshops/1")
    await client.get("/api/workshops/999")
    found = samples((await client.get("/metrics")).text)
    assert found[("GET", "/api/workshops", "200")] == 2
    assert found[("GET", "/api/workshops/{workshop_id}", "200")] == 1
    assert found[("GET", "/api/workshops/{workshop_id}", "404")] == 1


async def test_an_unknown_path_is_one_series_not_one_per_url(client):
    for n in range(5):
        await client.get(f"/no/such/page/{n}")
    found = samples((await client.get("/metrics")).text)
    unmatched = {k: v for k, v in found.items() if k[1] == "unmatched"}
    assert unmatched == {("GET", "unmatched", "404"): 5}


async def test_a_server_error_is_counted_as_500(app, client):
    @app.get("/boom-for-test")
    async def boom():
        raise RuntimeError("planted for the test")

    import httpx

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/boom-for-test")
        assert r.status_code == 500
        found = samples((await c.get("/metrics")).text)
    assert found[("GET", "/boom-for-test", "500")] == 1


async def test_metrics_and_healthz_are_not_counted(client):
    await client.get("/healthz")
    await client.get("/metrics")
    found = samples((await client.get("/metrics")).text)
    assert not [k for k in found if k[1] in ("/healthz", "/metrics")]
