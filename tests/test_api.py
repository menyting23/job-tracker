from jobtracker.models import JobPosting


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_application_round_trip(client):
    r = client.post(
        "/applications",
        json={
            "company": "Acme",
            "role": "ML Engineer",
            "source": "referral",
            "applied_date": "2026-11-01",
            "job_url": "https://acme.example/jobs/1",
        },
    )
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]
    assert r.json()["current_stage"] == "applied"

    r = client.post(
        f"/applications/{app_id}/events",
        json={"event_type": "interview", "event_date": "2026-11-10"},
    )
    assert r.status_code == 201

    detail = client.get(f"/applications/{app_id}").json()
    assert detail["current_stage"] == "interview"
    assert [e["event_type"] for e in detail["events"]] == ["applied", "interview"]

    listed = client.get("/applications", params={"stage": "interview"}).json()
    assert any(a["id"] == app_id for a in listed)


def test_duplicate_returns_409(client):
    body = {"company": "Acme", "role": "DA", "applied_date": "2026-11-01"}
    assert client.post("/applications", json=body).status_code == 201
    assert client.post("/applications", json=body).status_code == 409


def test_validation_errors(client):
    assert client.post("/applications", json={"company": "", "role": "x"}).status_code == 422
    assert (
        client.post(
            "/applications", json={"company": "a", "role": "b", "source": "nope"}
        ).status_code
        == 422
    )


def test_event_404(client):
    r = client.post("/applications/999999/events", json={"event_type": "interview"})
    assert r.status_code == 404


def test_csv_upload(client):
    csv = "company,role,applied_date\nAcme,DA,2026-10-01\nBeta,DE,2026-10-02\n"
    r = client.post("/import/csv", files={"file": ("a.csv", csv, "text/csv")})
    assert r.json() == {"created": 2, "skipped_duplicates": 0, "errors": []}


def test_contacts(client):
    assert client.post("/contacts", json={"name": "Jane", "company": "Acme"}).status_code == 201
    assert client.get("/contacts").json()[0]["name"] == "Jane"


def test_posting_apply_and_dismiss(client, session):
    p = JobPosting(
        source="greenhouse",
        external_id="1",
        company="Agoda",
        title="Data Scientist",
        url="https://example.com/p/1",
        score=80,
        status="new",
    )
    q = JobPosting(
        source="greenhouse",
        external_id="2",
        company="Agoda",
        title="Data Analyst",
        url="https://example.com/p/2",
        score=70,
        status="new",
    )
    session.add_all([p, q])
    session.flush()

    r = client.post(f"/postings/{p.id}/apply")
    assert r.status_code == 201
    assert r.json()["source"] == "discovered"
    assert r.json()["posting_id"] == p.id

    assert client.post(f"/postings/{q.id}/dismiss").json()["status"] == "dismissed"
    statuses = {x["id"]: x["status"] for x in client.get("/postings").json()}
    assert statuses[p.id] == "applied"
    assert client.post("/postings/999999/apply").status_code == 404
