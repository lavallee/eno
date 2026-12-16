"""End-to-end server tests via FastAPI's TestClient. Confirms wiring,
not query semantics (those live in test_queries.py)."""

from pathlib import Path

import pytest
from eno.config import index_path
from eno.indexer import index_vault
from eno_service import __version__
from eno_service.server import create_app
from fastapi.testclient import TestClient


@pytest.fixture()
def vault(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / "Alpha.md").write_text(
        "---\norigin: human\nstage: active\n---\n# Alpha\n\nlink to [[Beta]] and [[Ghost]]\n"
    )
    (tmp_path / "Beta.md").write_text("# Beta\n\nback to [[Alpha]]\n")
    (tmp_path / "Orphan.md").write_text("# Orphan\n\nnothing inbound")
    monkeypatch.setenv("ENO_VAULT_DIR", str(tmp_path))
    monkeypatch.setenv("ENO_DIR", str(tmp_path / ".eno"))
    index_vault(tmp_path)
    return tmp_path


@pytest.fixture()
def client(vault: Path) -> TestClient:
    return TestClient(create_app())


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["read_only"] is False
    assert isinstance(body["version"], str)
    assert body["version"] == __version__


def test_search(client: TestClient):
    r = client.get("/search", params={"q": "alpha"})
    assert r.status_code == 200
    paths = [h["path"] for h in r.json()]
    assert "Alpha.md" in paths


def test_search_body_text(client: TestClient):
    r = client.get("/search", params={"q": "nothing inbound", "kind": "text"})
    assert r.status_code == 200
    assert [hit["path"] for hit in r.json()] == ["Orphan.md"]


def test_note_returns_view_with_excerpt(client: TestClient):
    r = client.get("/note", params={"path": "Alpha.md"})
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "Alpha"
    assert body["frontmatter"]["origin"] == "human"
    assert body["excerpt"]


def test_note_404(client: TestClient):
    r = client.get("/note", params={"path": "Nope.md"})
    assert r.status_code == 404


def test_neighbors(client: TestClient):
    r = client.get("/neighbors", params={"path": "Alpha.md"})
    assert r.status_code == 200
    body = r.json()
    assert any(b["path"] == "Beta.md" for b in body["backlinks"])
    assert any(o["path"] == "Beta.md" for o in body["outbound"])


def test_orphans(client: TestClient):
    r = client.get("/orphans")
    assert r.status_code == 200
    paths = [n["path"] for n in r.json()]
    assert "Orphan.md" in paths


def test_broken_links(client: TestClient):
    r = client.get("/broken-links")
    assert r.status_code == 200
    targets = [b["target_text"] for b in r.json()]
    assert "Ghost" in targets


def test_hot(client: TestClient):
    r = client.get("/hot", params={"agent_name": "Weaver"})
    assert r.status_code == 200
    body = r.json()
    assert body["agent_name"] == "Weaver"
    assert body["generated_at"]
    # Fixture has Alpha→Beta+Ghost (out=1, in=1, score=0 → not in default frontier),
    # but recent_appends should at least include some notes.
    assert isinstance(body["frontier"], list)
    assert isinstance(body["recent_appends"], list)
    assert isinstance(body["top_concepts"], list)
    assert isinstance(body["agent_recent"], list)


def test_frontier(client: TestClient):
    r = client.get("/frontier")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body, list)
    # Alpha → Beta + Ghost: out=1 (Beta resolves; Ghost doesn't), in=1 (Beta).
    # Score = 0 by default; expect Alpha excluded unless include_nonpositive.
    r2 = client.get("/frontier", params={"include_nonpositive": "true"})
    assert r2.status_code == 200
    paths = [f["path"] for f in r2.json()]
    assert "Alpha.md" in paths


def test_hygiene(client: TestClient):
    r = client.get("/hygiene")
    assert r.status_code == 200
    body = r.json()
    assert body["counts"]["total"] == 3
    # Beta and Orphan lack frontmatter
    assert body["counts"]["origin"] == 2


def test_search_unknown_kind_400(client: TestClient):
    r = client.get("/search", params={"q": "x", "kind": "bogus"})
    assert r.status_code == 400


def test_hygiene_propose(client: TestClient):
    r = client.post("/hygiene/propose", json={"include_unknown": False})
    assert r.status_code == 200
    body = r.json()
    assert "proposals" in body
    assert body["total_notes"] >= 3
    paths = {p["path"] for p in body["proposals"]}
    # Alpha already has origin → not in proposals
    assert "Alpha.md" not in paths
    # Orphan and Beta lack origin → eligible
    assert "Beta.md" in paths or "Orphan.md" in paths


def test_classify_broken_links_endpoint(client: TestClient):
    r = client.get("/classify-broken-links")
    assert r.status_code == 200
    body = r.json()
    assert "drift" in body
    assert "concepts" in body
    # Alpha has [[Ghost]] which doesn't resolve and doesn't fuzzy-match anything
    targets = [c["target_text"] for c in body["concepts"]]
    assert "Ghost" in targets


def test_garden_endpoint(client: TestClient):
    r = client.post("/garden", json={})
    assert r.status_code == 200
    body = r.json()
    assert "resurfacing" in body
    assert "concepts" in body
    assert "drift" in body
    assert "duplicates" in body
    assert "stubs" in body
    assert "stale" in body
    assert "stats" in body


def test_create_note_endpoint(vault: Path, client: TestClient):
    r = client.post(
        "/note/create",
        json={
            "path": "FromService.md",
            "body": "service-created body",
            "author": "TestAgent",
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"]
    assert data["indexed"]
    assert (vault / "FromService.md").exists()
    assert "[[TestAgent]]" in (vault / "FromService.md").read_text()


def test_create_note_endpoint_refuses_existing(vault: Path, client: TestClient):
    r = client.post(
        "/note/create",
        json={"path": "Alpha.md", "body": "should not overwrite"},
    )
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_append_to_note_endpoint(vault: Path, client: TestClient):
    r = client.post(
        "/note/append",
        json={"path": "Beta.md", "content": "new line via service"},
    )
    assert r.status_code == 200
    assert r.json()["ok"]
    assert "new line via service" in (vault / "Beta.md").read_text()


def test_note_endpoint_includes_flip_fields(tmp_path: Path, monkeypatch):
    bundle = tmp_path / "research" / "hosm"
    (bundle / "references").mkdir(parents=True)
    (bundle / "index.md").write_text('---\nokf_version: "0.4"\nflip: "0.4"\n---\n# HOSM\n')
    (bundle / "references" / "paper.md").write_text("---\nid: A1\naliases: [A1]\n---\n# Paper\n")
    (tmp_path / ".flip").mkdir()
    (tmp_path / ".flip" / "workspace.toml").write_text('[notebooks]\nhosm = "research/hosm"\n')
    monkeypatch.setenv("ENO_VAULT_DIR", str(tmp_path))
    monkeypatch.setenv("ENO_DIR", str(tmp_path / ".eno"))
    index_vault(tmp_path)
    client = TestClient(create_app())

    r = client.get("/note", params={"path": "research/hosm/references/paper.md"})
    assert r.status_code == 200
    body = r.json()
    assert body["flip_id"] == "A1"
    assert body["bundle_path"] == "research/hosm"
    assert body["bundle_handle"] == "hosm"


def test_note_endpoint_flip_fields_null_on_plain_vault(client: TestClient):
    r = client.get("/note", params={"path": "Alpha.md"})
    assert r.status_code == 200
    body = r.json()
    assert body["flip_id"] is None
    assert body["bundle_path"] is None
    assert body["bundle_handle"] is None


def test_garden_endpoint_includes_flip_refs(client: TestClient):
    r = client.post("/garden", json={})
    assert r.status_code == 200
    body = r.json()
    assert "flip_refs" in body
    assert body["flip_refs"] == []  # plain fixture vault has no flip bundles


def test_hygiene_apply(vault: Path, client: TestClient):
    proposals = [
        {
            "path": "Beta.md",
            "add": {"origin": "human"},
            "confidence": "medium",
            "reason": "test",
        }
    ]
    r = client.post(
        "/hygiene/apply", json={"proposals": proposals, "dry_run": False}
    )
    assert r.status_code == 200
    results = r.json()["results"]
    assert results[0]["ok"]
    assert results[0]["applied"] == {"origin": "human"}
    # Verify the file was actually mutated
    new = (vault / "Beta.md").read_text()
    assert "origin: human" in new
    assert new.startswith("---\n")


# ---- OKF v0.2 consumer surface --------------------------------------------


@pytest.fixture()
def okf_vault(tmp_path: Path, monkeypatch) -> Path:
    """A one-page OKF bundle carrying the portable trust families plus an
    unknown extension key."""
    (tmp_path / "bundle").mkdir()
    (tmp_path / "bundle" / "index.md").write_text('---\nokf_version: "0.2"\n---\n# Bundle\n')
    (tmp_path / "bundle" / "metric.md").write_text(
        "---\n"
        "type: Metric\n"
        "title: Parcel cost\n"
        "status: stable\n"
        "stale_after: 2020-01-01\n"
        "generated: { by: costing_agent/v3, at: 2026-07-01T10:00:00Z }\n"
        "verified: { by: human:rivera, at: 2026-06-10T09:00:00Z }\n"
        "sources:\n"
        "  - { id: policy, resource: /policy.md, title: Policy }\n"
        "x_department: logistics\n"
        "---\n"
        "# Parcel cost\n\nDefined against [the policy](/policy.md).\n"
    )
    (tmp_path / "bundle" / "policy.md").write_text("---\ntype: Reference\n---\n# Policy\n")
    monkeypatch.setenv("ENO_VAULT_DIR", str(tmp_path))
    monkeypatch.setenv("ENO_DIR", str(tmp_path / ".eno"))
    index_vault(tmp_path)
    return tmp_path


@pytest.fixture()
def okf_client(okf_vault: Path) -> TestClient:
    return TestClient(create_app())


def test_note_carries_trust_summary_and_unknown_keys(okf_client: TestClient):
    r = okf_client.get("/note", params={"path": "bundle/metric.md"})
    assert r.status_code == 200
    body = r.json()
    assert body["trust"] == (
        "status: stable · generated 2026-07-01 by costing_agent/v3 · "
        "verified ×1 (1 human) · stale 2020-01-01 · sources: 1"
    )
    assert body["frontmatter"]["x_department"] == "logistics"


def test_note_trust_is_null_on_a_plain_vault(client: TestClient):
    r = client.get("/note", params={"path": "Alpha.md"})
    assert r.json()["trust"] is None


def test_neighbors_carries_trust_and_markdown_edges(okf_client: TestClient):
    r = okf_client.get("/neighbors", params={"path": "bundle/policy.md"})
    assert r.status_code == 200
    body = r.json()
    assert [b["path"] for b in body["backlinks"]] == ["bundle/metric.md"]
    assert body["trust"] is None  # policy.md carries no trust frontmatter


def test_trust_endpoint(okf_client: TestClient):
    r = okf_client.get("/trust")
    assert r.status_code == 200
    body = r.json()
    checks = {(c["path"], c["check"]) for c in body["candidates"]}
    assert ("bundle/metric.md", "stale_after") in checks
    assert ("bundle/metric.md", "changed_since_verified") in checks
    assert body["counts"]["stale_after"] == 1


def test_trust_endpoint_empty_on_a_plain_vault(client: TestClient):
    r = client.get("/trust")
    assert r.status_code == 200
    assert r.json()["candidates"] == []


# ---- ENO_READ_ONLY=1 enforcement -------------------------------------------


def test_read_only_blocks_all_mutating_endpoints_and_allows_reads(
    vault: Path, client: TestClient, monkeypatch
):
    monkeypatch.setenv("ENO_READ_ONLY", "1")

    beta_before = (vault / "Beta.md").read_text()
    # Add an unindexed note on disk so we can prove POST /index does not index it.
    (vault / "Unindexed.md").write_text("# Unindexed\n\nshould stay unindexed\n")
    db_bytes_before = index_path(vault).read_bytes()

    # Read endpoints remain 200 and /health reports read_only=True + version.
    r_health = client.get("/health")
    assert r_health.status_code == 200
    health_body = r_health.json()
    assert health_body["ok"] is True
    assert health_body["read_only"] is True
    assert isinstance(health_body["version"], str)
    assert health_body["version"] == __version__

    r_search = client.get("/search", params={"q": "alpha"})
    assert r_search.status_code == 200
    assert "Alpha.md" in [h["path"] for h in r_search.json()]

    r_trust = client.get("/trust")
    assert r_trust.status_code == 200

    # All 4 mutating POST endpoints must return 403 and leave vault/index untouched.
    r_index = client.post("/index")
    assert r_index.status_code == 403
    assert "read-only" in r_index.json()["detail"].lower()

    r_hygiene = client.post(
        "/hygiene/apply",
        json={
            "proposals": [
                {
                    "path": "Beta.md",
                    "add": {"origin": "human"},
                    "confidence": "medium",
                    "reason": "test",
                }
            ],
            "dry_run": False,
        },
    )
    assert r_hygiene.status_code == 403
    assert "read-only" in r_hygiene.json()["detail"].lower()

    r_create = client.post(
        "/note/create",
        json={"path": "Blocked.md", "body": "must not be written"},
    )
    assert r_create.status_code == 403
    assert "read-only" in r_create.json()["detail"].lower()

    r_append = client.post(
        "/note/append",
        json={"path": "Beta.md", "content": "must not be appended"},
    )
    assert r_append.status_code == 403
    assert "read-only" in r_append.json()["detail"].lower()

    # Vault files and index database are completely untouched.
    assert not (vault / "Blocked.md").exists()
    assert (vault / "Beta.md").read_text() == beta_before
    assert index_path(vault).read_bytes() == db_bytes_before
    r_unindexed = client.get("/search", params={"q": "Unindexed"})
    assert r_unindexed.status_code == 200
    assert r_unindexed.json() == []
