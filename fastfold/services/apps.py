"""Run any Fastfold app by its key.

Every app publishes a guide at ``GET /v1/apps/{app_key}/guide``: how it runs, its input
schema, and worked examples. This service reads that guide to decide which endpoint to
call, so an app that is added to the platform works here without a new SDK release. The
MCP server's ``list_apps``, ``get_app_guide`` and ``run_app`` tools use the same guides.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

from ..errors import APIError
from ..http import HTTPClient

TERMINAL_STATUSES = {"COMPLETED", "FAILED", "STOPPED"}


@dataclass
class AppRun:
    """A run started by ``client.apps.run``."""

    run_id: str  # "job:<id>" or "workflow:<id>", the same form the MCP tools use
    kind: str  # "job" or "workflow"
    id: str  # the bare job or workflow id
    app_key: Optional[str] = None
    name: Optional[str] = None
    status: Optional[str] = None
    dashboard_url: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)


RunRef = Union[AppRun, str]


def _split(run: RunRef) -> "tuple[str, str]":
    """Return (kind, id) for an AppRun or a "job:<id>" / "workflow:<id>" string."""
    if isinstance(run, AppRun):
        return run.kind, run.id
    text = str(run or "").strip()
    kind, _, raw_id = text.partition(":")
    if kind not in {"job", "workflow"} or not raw_id.strip():
        raise ValueError('run must be an AppRun or a run id such as "job:<id>" or "workflow:<id>".')
    return kind, raw_id.strip()


class AppsService:
    def __init__(self, http: HTTPClient):
        self._http = http

    def list(
        self,
        *,
        query: Optional[str] = None,
        category: Optional[str] = None,
        enabled_only: bool = True,
    ) -> List[Dict[str, Any]]:
        """The apps that can be run through the API.

        With ``enabled_only`` (the default), only the apps this account has access to.
        """
        params = {"limit": 200}
        if query:
            params["q"] = query
        if category:
            params["category"] = category
        data = self._http.get("/v1/apps", params=params)
        rows = data.get("data") if isinstance(data, dict) else None
        apps = []
        for row in rows or []:
            if not isinstance(row, dict) or not row.get("has_guide"):
                continue
            if enabled_only and not row.get("has_access"):
                continue
            apps.append(row)
        return apps

    def guide(self, app_key: str) -> Dict[str, Any]:
        """How to run one app: when to use it, its input schema, examples, and what comes back.

        The guide itself is under the ``guide`` key of the returned dictionary.
        """
        return self._http.get(f"/v1/apps/{str(app_key).strip()}/guide")

    def run(self, app_key: str, input: Dict[str, Any], *, name: Optional[str] = None) -> AppRun:
        """Start a run of an app. This uses compute and spends credits from the workspace.

        ``input`` is the object the app's guide describes. Copy the shape of one of the
        guide's examples and change the values. Returns at once; follow it with ``wait``
        and ``results``.
        """
        if not isinstance(input, dict):
            raise ValueError("input must be a dictionary matching the app's input schema.")
        key = str(app_key).strip()
        info = self.guide(key)
        guide = info.get("guide") if isinstance(info, dict) else None
        if not isinstance(guide, dict):
            raise APIError(f"{key} cannot be run through the API.")
        if not info.get("has_access"):
            raise APIError(
                f"This account does not have access to {info.get('name') or key} yet. "
                "Request it at https://fastfold.ai/apps."
            )

        run = guide.get("run") or {}
        kind = str(run.get("kind") or "")
        label = (name or "").strip() or f"{info.get('name') or key} via SDK"
        if kind == "job":
            body = {"name": label, **input}
            params = dict(body.get("params") or {})
            if run.get("default_model"):
                params.setdefault("modelName", run["default_model"])
            body["params"] = params
            created = self._http.post("/v1/jobs", json=body)
            run_kind, raw_id, status = "job", str(created.get("jobId") or ""), created.get("jobStatus")
        elif kind == "workflow_yml":
            if not input.get("workflow_yml"):
                raise ValueError(f"{key} needs input['workflow_yml'].")
            created = self._http.post(
                "/v1/workflows/graph/from-yaml",
                json={
                    "workflow_name": run.get("workflow_name"),
                    "name": label,
                    "workflow_yml": input["workflow_yml"],
                    "execute": True,
                },
            )
            run_kind, raw_id, status = "workflow", str(created.get("workflow_id") or ""), created.get("status")
        elif kind == "workflow":
            created = self._http.post(
                "/v1/workflows",
                json={"workflow_name": run.get("workflow_name"), "name": label, "workflow_input": input},
            )
            run_kind, raw_id, status = "workflow", str(created.get("workflow_id") or ""), created.get("status")
        else:
            raise APIError(f"{key} has a run kind this SDK version does not know: {kind or 'none'}. Upgrade fastfold-ai.")

        if not raw_id:
            raise APIError("Fastfold did not return a run id.")
        dashboard = str((guide.get("results") or {}).get("dashboard") or "").replace("{id}", raw_id)
        return AppRun(
            run_id=f"{run_kind}:{raw_id}",
            kind=run_kind,
            id=raw_id,
            app_key=key,
            name=label,
            status=status,
            dashboard_url=dashboard or None,
            raw=created if isinstance(created, dict) else {},
        )

    def status(self, run: RunRef) -> str:
        """The current status of a run, for example RUNNING or COMPLETED."""
        kind, raw_id = _split(run)
        if kind == "job":
            data = self._http.get(f"/v1/jobs/{raw_id}/results")
            return str((data.get("job") or {}).get("status") or "")
        data = self._http.get(f"/v1/workflows/status/{raw_id}")
        return str(data.get("status") or "")

    def wait(
        self,
        run: RunRef,
        *,
        poll_interval: float = 5.0,
        timeout: Optional[float] = None,
        raise_on_failure: bool = True,
        log: bool = True,
    ) -> str:
        """Wait until a run finishes, and return its final status.

        Raises ``APIError`` when the run fails or is stopped, unless ``raise_on_failure``
        is false. Raises ``TimeoutError`` after ``timeout`` seconds.
        """
        kind, raw_id = _split(run)
        started = time.time()
        while True:
            status = self.status(run)
            if log:
                print(f"[Fastfold] {kind} {raw_id} status: {status}")
            if status in TERMINAL_STATUSES:
                if status != "COMPLETED" and raise_on_failure:
                    raise APIError(f"The run {status.lower()} before it completed.")
                return status
            if timeout is not None and (time.time() - started) > timeout:
                raise TimeoutError(f"Timed out waiting for the run to complete after {timeout} seconds")
            time.sleep(max(0.1, poll_interval))

    def results(self, run: RunRef) -> Dict[str, Any]:
        """What a finished run produced.

        For a fold job, the API's job results: the job with its sequences, structure file
        URLs and metrics.

        For a workflow, a dictionary with ``status`` and ``tasks``. Each task has its
        ``result`` (what the app's guide describes, for example ``result["rows"]`` for
        ADMET), its ``output_library_items``, and ``parsed_results`` when the platform
        parses metrics for that task type.

        File links are signed and expire, so call this again when you need a fresh link.
        """
        kind, raw_id = _split(run)
        if kind == "job":
            return self._http.get(f"/v1/jobs/{raw_id}/results")

        def has_results(workflow: Dict[str, Any]) -> bool:
            return any(isinstance(t, dict) and t.get("result_raw_json") for t in workflow.get("tasks") or [])

        data = self._http.get(f"/v1/workflows/{raw_id}")
        # A workflow is marked completed a moment before its task results are saved.
        for _ in range(3):
            if str(data.get("status") or "") != "COMPLETED" or has_results(data):
                break
            time.sleep(2)
            data = self._http.get(f"/v1/workflows/{raw_id}")

        parsed: Dict[str, Any] = {}
        try:
            task_results = self._http.get(f"/v1/workflows/task-results/{raw_id}")
            for row in task_results.get("tasksResults") or []:
                if isinstance(row, dict) and row.get("parsed_results"):
                    parsed[str(row.get("task_id"))] = row["parsed_results"]
        except APIError:
            pass

        tasks = []
        for task in data.get("tasks") or []:
            if not isinstance(task, dict):
                continue
            raw = task.get("result_raw_json") if isinstance(task.get("result_raw_json"), dict) else {}
            # The app's own output is under "result". The rest is the echoed input, the
            # job log and worker details, which are large and are not results.
            result = raw.get("result") if isinstance(raw.get("result"), dict) else {
                key: value for key, value in raw.items() if key not in {"log_excerpt", "input"}
            }
            tasks.append(
                {
                    "task_id": task.get("task_id"),
                    "task_type": task.get("task_type"),
                    "status": task.get("status"),
                    "seconds": task.get("completion_time_in_seconds"),
                    "result": result,
                    "output_library_items": task.get("output_library_items") or [],
                    "parsed_results": parsed.get(str(task.get("task_id"))),
                }
            )
        return {
            "run_id": f"workflow:{raw_id}",
            "status": data.get("status"),
            "workflow_type": data.get("workflow_type"),
            "name": data.get("name"),
            "tasks": tasks,
        }
