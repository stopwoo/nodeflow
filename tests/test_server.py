"""서버: 화면이 쓰는 API가 엔진을 통해 동작하는가."""

import time

from fastapi.testclient import TestClient

from nodeflow.server.app import create_app


def wait_until(client, run_id, statuses=("waiting", "done", "failed"), timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        rec = client.get(f"/api/runs/{run_id}").json()
        if rec["status"] in statuses:
            return rec
        time.sleep(0.05)
    raise AssertionError("Run이 끝나지 않았습니다")


def test_api_flow(kit):
    with TestClient(create_app(env=kit.env)) as client:
        types = {t["type"]: t for t in client.get("/api/node-types").json()}
        assert {"db.read", "if", "subflow", "loop", "approval.line", "approval.common"} <= set(types)
        assert types["db.read"]["ui"] == {"color": "#3b82f6", "icon": "db"}
        # 모양은 하나: 종류마다 색·아이콘이 달라야 한다 (공통 노드는 한 색으로 묶어 보인다)
        uis = [(t["ui"]["color"], t["ui"]["icon"]) for t in types.values()
               if not t.get("alias_of") and not t.get("common")]
        assert len(set(c for c, _ in uis)) == len(uis) and len(set(i for _, i in uis)) == len(uis)

        view = client.get("/api/pipelines/storage_stop_request.json").json()
        assert view["report"]["ok"] and view["ports"]["reason_loop"]["exits"] == ["done", "limit"]

        ports = client.post("/api/node-ports", json={"type": "db.read", "config": {"sql": "SELECT :a, :b"}}).json()
        assert list(ports["inputs"]) == ["a", "b"]

        bad = client.post("/api/validate", json={"name": "x", "start": "a", "nodes": [], "edges": []}).json()
        assert not bad["report"]["ok"]

        rec = client.post("/api/runs", json={"pipeline": "storage_stop_request.json", "inputs": {"user_id": "u2"}}).json()
        rec = wait_until(client, rec["run_id"])
        assert rec["status"] == "waiting" and rec["waiting"] == ["pick_device"]
        client.post(f"/api/runs/{rec['run_id']}/resume", json={"answers": {"pick_device": "D-201"}})
        rec = wait_until(client, rec["run_id"], ("waiting", "done", "failed"))
        rec = wait_until(client, rec["run_id"]) if rec["status"] == "running" else rec
        assert rec["waiting"] == ["reason_loop/ask_reason"]
        client.post(f"/api/runs/{rec['run_id']}/resume", json={"answers": "업무 이동으로 장치를 반납하려고 합니다"})
        rec = wait_until(client, rec["run_id"], ("done", "failed"))
        assert rec["status"] == "done" and rec["logs"]

        assert client.post("/api/runs", json={"pipeline": "add_three.json", "inputs": {}}).status_code == 400
        assert any(r["run_id"] == rec["run_id"] for r in client.get("/api/runs").json())


def test_save_pipeline(kit):
    with TestClient(create_app(env=kit.env)) as client:
        p = client.get("/api/pipelines/add_three.json").json()["pipeline"]
        p["version"] = "1.1"
        p["nodes"][0]["size"] = [240, 130]  # 화면에서 바꾼 크기
        p["nodes"][1]["collapsed"] = True  # 화면에서 제목만 보이게 접음
        res = client.put("/api/pipelines/new_copy.json", json=p)
        assert res.status_code == 200 and res.json()["report"]["ok"]
        saved = kit.env.loader.load("new_copy.json")
        assert saved.version == "1.1" and saved.nodes[0].size == [240, 130] and saved.nodes[1].collapsed is True
        assert kit.run("new_copy.json", {"a": 1, "b": 2, "c": 3, "d": 4})["outputs"] == {"sum": 10}
        assert client.put("/api/pipelines/..%2Fevil.json", json=p).status_code >= 400
        assert client.put("/api/pipelines/.hidden.json", json=p).status_code == 400
        assert not (kit.tmp / "evil.json").exists()
