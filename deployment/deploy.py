"""Publish every semantic model and report in sample/ to a Fabric workspace, then refresh each model.

Reads FABRIC_WORKSPACE_ID, FABRIC_TENANT_ID, FABRIC_SERVICE_PRINCIPAL_ID and
FABRIC_SERVICE_PRINCIPAL_SECRET, and writes fab-test-results/deployment.json.
"""

import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from azure.core.exceptions import AzureError
from azure.identity import ClientSecretCredential
from fabric_cicd import FabricWorkspace, publish_all_items


FABRIC_API = "https://api.fabric.microsoft.com/v1"
POWER_BI_API = "https://api.powerbi.com/v1.0/myorg"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
POWER_BI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"
ITEM_TYPES = ["SemanticModel", "Report"]
REPOSITORY = Path(__file__).resolve().parents[1]
SAMPLE_DIR = REPOSITORY / "sample"
RESULTS_DIR = REPOSITORY / "fab-test-results"
REFRESH_TIMEOUT_SECONDS = 3600
REFRESH_POLL_INTERVAL_SECONDS = 10


def required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required pipeline variable {name} is not set.")
    # Azure DevOps passes an undefined variable through as its literal "$(NAME)".
    if value.startswith("$("):
        raise RuntimeError(f"Pipeline variable {value[2:].rstrip(')')} is not set.")
    return value


def api_request(method, url, token, body=None):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    request = Request(url, data=data, headers=headers, method=method)

    try:
        with urlopen(request, timeout=30) as response:
            response_body = response.read()
            payload = json.loads(response_body) if response_body else {}
            return response.status, response.headers, payload
    except HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"API request failed with HTTP {error.code}: {details}"
        ) from None


def discover_semantic_models(directory):
    """Return the display name of every semantic model under directory."""
    names = []
    for platform_file in sorted(directory.rglob(".platform")):
        metadata = json.loads(platform_file.read_text(encoding="utf-8"))["metadata"]
        if metadata["type"] != "SemanticModel":
            continue
        name = metadata["displayName"]
        # The DAX test stage finds the published model by its folder name.
        if platform_file.parent.name != f"{name}.SemanticModel":
            raise RuntimeError(
                f"Folder {platform_file.parent.name!r} must be named "
                f"'{name}.SemanticModel' to match its displayName in .platform."
            )
        if name in names:
            raise RuntimeError(f"Multiple semantic models in {directory} are named {name!r}.")
        names.append(name)
    if not names:
        raise RuntimeError(f"No semantic models were found in {directory}.")
    return names


def find_semantic_model_id(items, model_name):
    matches = [
        item
        for item in items
        if item.get("type") == "SemanticModel"
        and item.get("displayName") == model_name
    ]
    if not matches:
        raise RuntimeError(f"Semantic model {model_name!r} was not found.")
    if len(matches) > 1:
        raise RuntimeError(f"Multiple semantic models named {model_name!r} were found.")
    return matches[0]["id"]


def list_semantic_models(workspace_id, token):
    url = f"{FABRIC_API}/workspaces/{workspace_id}/items?type=SemanticModel"
    items = []
    while url:
        _, _, payload = api_request("GET", url, token)
        items.extend(payload.get("value", []))
        continuation = payload.get("continuationToken")
        url = (
            f"{FABRIC_API}/workspaces/{workspace_id}/items?"
            f"{urlencode({'type': 'SemanticModel', 'continuationToken': continuation})}"
            if continuation
            else None
        )
    return items


def wait_for_refresh(
    workspace_id,
    model_id,
    request_id,
    token,
    request_fn=api_request,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
    timeout_seconds=REFRESH_TIMEOUT_SECONDS,
    poll_interval_seconds=REFRESH_POLL_INTERVAL_SECONDS,
    known_request_ids=None,
):
    known_request_ids = known_request_ids or set()
    deadline = monotonic_fn() + timeout_seconds
    url = (
        f"{POWER_BI_API}/groups/{workspace_id}/datasets/{model_id}/refreshes?"
        f"{urlencode({'$top': 10})}"
    )

    while True:
        _, _, payload = request_fn("GET", url, token)
        history = payload.get("value", [])
        if request_id:
            refresh = next(
                (item for item in history if item.get("requestId") == request_id),
                None,
            )
        else:
            new_refreshes = [
                item
                for item in history
                if item.get("requestId")
                and item.get("requestId") not in known_request_ids
            ]
            if len(new_refreshes) > 1:
                raise RuntimeError(
                    "Unable to uniquely identify the requested semantic model refresh."
                )
            refresh = new_refreshes[0] if new_refreshes else None

        if refresh:
            status = refresh.get("status")
            if status == "Completed":
                return
            if status in {"Failed", "Cancelled", "Disabled"}:
                raise RuntimeError(f"Semantic model refresh failed ({status}).")

        remaining = deadline - monotonic_fn()
        if remaining <= 0:
            raise RuntimeError("Timed out waiting for semantic model refresh.")
        sleep_fn(min(poll_interval_seconds, remaining))


def refresh_semantic_model(workspace_id, model_id, credential):
    token = credential.get_token(POWER_BI_SCOPE).token
    url = f"{POWER_BI_API}/groups/{workspace_id}/datasets/{model_id}/refreshes"
    history_url = f"{url}?{urlencode({'$top': 10})}"
    _, _, previous_history = api_request("GET", history_url, token)
    known_request_ids = {
        item["requestId"]
        for item in previous_history.get("value", [])
        if item.get("requestId")
    }

    status, headers, payload = api_request(
        "POST", url, token, {"notifyOption": "NoNotification"}
    )
    if status not in {200, 202}:
        raise RuntimeError(f"Refresh request failed with HTTP {status}.")
    if payload.get("status") == "Completed":
        return

    request_id = headers.get("x-ms-request-id") or payload.get("requestId")
    if request_id:
        wait_for_refresh(workspace_id, model_id, request_id, token)
    else:
        wait_for_refresh(
            workspace_id,
            model_id,
            None,
            token,
            known_request_ids=known_request_ids,
        )


def write_manifest(path, manifest):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main():
    workspace_id = required_env("FABRIC_WORKSPACE_ID")
    tenant_id = required_env("FABRIC_TENANT_ID")
    client_id = required_env("FABRIC_SERVICE_PRINCIPAL_ID")
    client_secret = required_env("FABRIC_SERVICE_PRINCIPAL_SECRET")
    output_path = RESULTS_DIR / "deployment.json"
    model_names = discover_semantic_models(SAMPLE_DIR)
    credential = ClientSecretCredential(
        tenant_id=tenant_id,
        client_id=client_id,
        client_secret=client_secret,
    )
    models = [{"name": name, "refresh_status": "pending"} for name in model_names]
    manifest = {
        "items": ITEM_TYPES,
        "deployment_status": "running",
        "models": models,
    }

    try:
        workspace = FabricWorkspace(
            workspace_id=workspace_id,
            repository_directory=str(SAMPLE_DIR),
            token_credential=credential,
            item_type_in_scope=ITEM_TYPES,
        )
        publish_all_items(workspace)
        model_token = credential.get_token(FABRIC_SCOPE).token
        items = list_semantic_models(workspace_id, model_token)
        model_ids = {name: find_semantic_model_id(items, name) for name in model_names}
        manifest["deployment_status"] = "completed"
        write_manifest(output_path, manifest)
        print(f"Published semantic models: {', '.join(model_names)}.", flush=True)

        # Refresh every model even when one fails, so a run reports all failures.
        failures = []
        for model in models:
            name = model["name"]
            try:
                refresh_semantic_model(workspace_id, model_ids[name], credential)
                model["refresh_status"] = "completed"
                print(f"{name}: refresh completed.", flush=True)
            except (AzureError, OSError, RuntimeError) as error:
                message = str(error)
                for value in (workspace_id, tenant_id, client_id, client_secret):
                    message = message.replace(value, "[redacted]")
                model["refresh_status"] = "failed"
                model["refresh_error"] = message
                failures.append(f"{name}: {message}")
                print(f"{name}: refresh failed.", flush=True)
            write_manifest(output_path, manifest)
        if failures:
            raise RuntimeError("Refresh failed for " + "; ".join(failures))
    finally:
        credential.close()


if __name__ == "__main__":
    main()
