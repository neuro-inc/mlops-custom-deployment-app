import json
import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from apolo_app_types_fixtures.constants import (
    APP_ID,
    APP_SECRETS_NAME,
    DEFAULT_ORG_NAME,
    DEFAULT_POSTGRES_CREDS,
    DEFAULT_PROJECT_NAME,
)
from apolo_sdk import Preset
from neuro_config_client import NvidiaGPUPreset
from openwebui.test_model_gateway import GATEWAY_API, GATEWAY_EMBEDDINGS_API
from openwebui.test_stored_inputs import STORED_INPUTS

from apolo_app_types.outputs.utils.discovery import (
    load_app_inputs,
    load_app_preprocessor,
)


HELM = shutil.which("helm")
PROJECT_ROOT = Path(__file__).resolve().parents[4]
GOLDENS_PATH = Path(__file__).parent / "goldens"
CHART = "charts/custom-deployment"
MAX_KUBE_APP_NAME_LENGTH = 53
NAMESPACE = "platform--test-org--test-project--a5e4118c50842e7acbd85e28"
KUBE_VERSION = "1.31.0"

APPLICATIONS = {
    app["name"]: app
    for app in yaml.safe_load((PROJECT_ROOT / ".apolo/applications.yaml").read_text())
    if app["helm_path"] == CHART
}

PRESETS = {
    "cpu-small": Preset(
        cpu=1.0,
        memory=4 * 2**30,
        credits_per_hour=Decimal("0.05"),
        available_resource_pool_names=("cpu_pool",),
    ),
    "gpu-small": Preset(
        cpu=4.0,
        memory=16 * 2**30,
        nvidia_gpu=NvidiaGPUPreset(count=1, memory=16 * 10**9),
        credits_per_hour=Decimal("0.2"),
        available_resource_pool_names=("gpu_pool",),
    ),
}

POSTGRES_CREDENTIALS = DEFAULT_POSTGRES_CREDS.model_dump(mode="json")
IMAGE = {"repository": "nginx", "tag": "1.27"}
DOCKER_CONFIG = (
    "eyJhdXRocyI6eyJyZWdpc3RyeS5leGFtcGxlLmNvbSI6eyJhdXRoIjoiZFhObGNqcHdZWE56In19fQ=="
)
CHAT_API = {
    "host": "llm-host",
    "port": 8000,
    "protocol": "https",
    "base_path": "/",
    "hf_model": {"model_hf_name": "llm-model", "tokenizer_hf_name": "llm-tokenizer"},
}
EMBEDDINGS_API = {
    "host": "text-embeddings-inference-host",
    "port": 3000,
    "protocol": "https",
    "base_path": "/",
    "hf_model": {"model_hf_name": "text-embeddings-inference-model"},
}
TRITON_DIGEST = "sha256:" + "0" * 64
TRITON_HF_TOKEN = {"token_name": "hf", "token": {"key": "hf-token"}}


def service_deployment(**fields: Any) -> dict[str, Any]:
    return {"preset": {"name": "cpu-small"}, "image": IMAGE, **fields}


def probe(config: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"enabled": True, "health_check_config": config, **fields}


def openwebui(auth: dict[str, Any], database: dict[str, Any]) -> dict[str, Any]:
    return {
        **STORED_INPUTS,
        "networking_config": {"ingress_http": {"auth": auth}},
        "database_config": {"database": database},
    }


def triton(**fields: Any) -> dict[str, Any]:
    return {
        "preset": {"name": "gpu-small"},
        "model_repository": {"files_path": {"path": "storage:triton/models"}},
        "hf_token": TRITON_HF_TOKEN,
        **fields,
    }


CASES = [
    ("service-deployment", "minimal", service_deployment(), None),
    (
        "service-deployment",
        "ingress-disabled",
        service_deployment(networking={"ingress_http": None}),
        None,
    ),
    (
        "service-deployment",
        "no-auth",
        service_deployment(
            networking={
                "ingress_http": {"auth": {"type": "no_auth"}},
                "ports": [{"name": "http", "port": 8080}],
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "custom-auth-middleware",
        service_deployment(
            networking={
                "ingress_http": {
                    "auth": {
                        "type": "custom_auth",
                        "middleware": {"name": "platform-custom-auth-middleware"},
                    }
                },
                "ports": [{"name": "web", "port": 3000, "path": "/ui"}],
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "autoscaling",
        service_deployment(
            autoscaling={
                "min_replicas": 2,
                "max_replicas": 5,
                "target_cpu_utilization_percentage": 70,
                "target_memory_utilization_percentage": 85,
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "config-map",
        service_deployment(
            config_map={
                "mount_path": {"path": "/etc/app"},
                "data": [
                    {"key": "settings.yaml", "value": "debug: false\nworkers: 4\n"},
                    {"key": "mode", "value": "production"},
                ],
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "storage-mounts",
        service_deployment(
            storage_mounts={
                "mounts": [
                    {
                        "storage_uri": {
                            "path": "storage://cluster/test-org/test-project/data"
                        },
                        "mount_path": {"path": "/data"},
                        "mode": {"mode": "rw"},
                    },
                    {
                        "storage_uri": {
                            "path": "storage://cluster/test-org/test-project/models"
                        },
                        "mount_path": {"path": "/models"},
                        "mode": {"mode": "r"},
                    },
                ]
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "health-checks",
        service_deployment(
            health_checks={
                "startup": probe(
                    {
                        "probe_type": "HTTP",
                        "port": 80,
                        "path": "/healthz",
                        "http_headers": {"X-Probe": "startup"},
                    },
                    initial_delay=10,
                    period=5,
                    failure_threshold=30,
                ),
                "liveness": probe(
                    {"probe_type": "TCP", "port": 80}, period=20, timeout=3
                ),
                "readiness": probe(
                    {"probe_type": "gRPC", "port": 9000, "service": "ready"}
                ),
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "exec-probe",
        service_deployment(
            health_checks={
                "liveness": probe(
                    {"probe_type": "Exec", "command": ["cat", "/tmp/healthy"]}
                )
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "image-pull-secret",
        service_deployment(
            image={
                "repository": "registry.example.com/team/app",
                "tag": "2.1.0",
                "pull_policy": "Always",
                "imagepullsecret": {"filecontents": DOCKER_CONFIG},
            }
        ),
        None,
    ),
    (
        "service-deployment",
        "env-from-secrets",
        service_deployment(
            container={
                "command": ["/bin/sh", "-c"],
                "args": ["exec nginx -g 'daemon off;'"],
                "env": [
                    {"name": "MODE", "value": "production"},
                    {"name": "API_TOKEN", "value": {"key": "api-token"}},
                ],
            },
            init_container=[
                {
                    "image": {"repository": "busybox", "tag": "1.36"},
                    "command": ["sh", "-c"],
                    "args": ["echo init"],
                    "env": [{"name": "DB_PASSWORD", "value": {"key": "db-password"}}],
                }
            ],
        ),
        None,
    ),
    (
        "service-deployment",
        "gpu-preset",
        service_deployment(preset={"name": "gpu-small"}),
        None,
    ),
    (
        "mlflow-core",
        "sqlite",
        {
            "preset": {"name": "cpu-small"},
            "ingress_http": {},
            "metadata_storage": {"database_type": "sqlite"},
            "artifact_store": {
                "path": "storage://cluster/test-org/test-project/mlflow-artifacts"
            },
        },
        None,
    ),
    (
        "mlflow-core",
        "postgres",
        {
            "preset": {"name": "cpu-small"},
            "ingress_http": {"auth": {"type": "no_auth"}},
            "metadata_storage": {"postgres_credentials": POSTGRES_CREDENTIALS},
        },
        None,
    ),
    (
        "vscode",
        "default",
        {"preset": {"name": "cpu-small"}, "vscode_specific": {}},
        None,
    ),
    (
        "vscode",
        "mlflow-and-extra-storage",
        {
            "preset": {"name": "gpu-small"},
            "vscode_specific": {},
            "extra_storage_mounts": {
                "mounts": [
                    {
                        "storage_uri": {
                            "path": "storage://cluster/test-org/test-project/datasets"
                        },
                        "mount_path": {"path": "/datasets"},
                        "mode": {"mode": "r"},
                    }
                ]
            },
            "mlflow_integration": {
                "internal_url": {
                    "host": f"mlflow-svc.{NAMESPACE}",
                    "port": 5000,
                    "protocol": "http",
                    "base_path": "/",
                }
            },
        },
        None,
    ),
    ("shell", "default", {"preset": {"name": "cpu-small"}}, None),
    (
        "shell",
        "passed-config",
        {"preset": {"name": "cpu-small"}},
        "eyJ0b2tlbiI6ICJ0ZXN0LXRva2VuIn0=",
    ),
    ("openwebui", "stored-sqlite", STORED_INPUTS, None),
    (
        "openwebui",
        "postgres-custom-auth",
        openwebui(
            {
                "type": "custom_auth",
                "middleware": {"name": "platform-custom-auth-middleware"},
            },
            {"database_type": "postgres", "credentials": POSTGRES_CREDENTIALS},
        ),
        None,
    ),
    (
        "openwebui",
        "no-auth",
        openwebui({"type": "no_auth"}, {"database_type": "sqlite"}),
        None,
    ),
    (
        "openwebui",
        "model-gateway",
        {
            **{
                key: value
                for key, value in STORED_INPUTS.items()
                if key != "llm_chat_api"
            },
            "openai_api": GATEWAY_API,
            "embeddings_api": GATEWAY_EMBEDDINGS_API,
        },
        None,
    ),
    (
        "private-gpt",
        "default",
        {
            "preset": {"name": "cpu-small"},
            "ingress_http": {},
            "llm_chat_api": CHAT_API,
            "pgvector_user": POSTGRES_CREDENTIALS,
            "embeddings_api": EMBEDDINGS_API,
            "private_gpt_specific": {"llm_temperature": 0.5},
        },
        None,
    ),
    (
        "fooocus",
        "default",
        {"preset": {"name": "gpu-small"}, "ingress_http": {}},
        None,
    ),
    (
        "jupyter",
        "default",
        {"preset": {"name": "cpu-small"}, "jupyter_specific": {}},
        None,
    ),
    (
        "jupyter",
        "custom-image",
        {
            "preset": {"name": "cpu-small"},
            "jupyter_specific": {
                "container_settings": {
                    "container_image": {"repository": "image-name", "tag": "latest"},
                    "container_config": {
                        "command": ["start-notebook.sh"],
                        "args": ["--NotebookApp.token=''"],
                    },
                }
            },
        },
        None,
    ),
    (
        "triton-inference-server",
        "both-endpoints",
        triton(
            image={"repository": f"nvcr.io/nvidia/tritonserver@{TRITON_DIGEST}"},
            ingress_http={},
            ingress_grpc={},
        ),
        None,
    ),
    (
        "triton-inference-server",
        "grpc-only-no-auth",
        triton(ingress_grpc={"auth": {"type": "no_auth"}}),
        None,
    ),
    (
        "triton-inference-server",
        "http-only-no-auth",
        triton(ingress_http={"auth": {"type": "no_auth"}}),
        None,
    ),
    ("triton-inference-server", "grpc-only", triton(ingress_grpc={}), None),
    ("triton-inference-server", "no-endpoints", triton(), None),
    (
        "triton-inference-server",
        "private-image-and-extra-settings",
        {
            "preset": {"name": "cpu-small"},
            "image": {
                "repository": "registry.example.com/team/triton",
                "tag": "2.1.0",
                "pull_policy": "Always",
                "imagepullsecret": {"filecontents": DOCKER_CONFIG},
            },
            "model_repository": {"files_path": {"path": "storage:triton/models"}},
            "hf_cache": {"files_path": {"path": "storage:.apps/hugging-face-cache"}},
            "server_extra_args": ["--log-verbose=1", "--log-file=/tmp/$x.log"],
            "extra_env_vars": [
                {"name": "PRICE", "value": "$5"},
                {"name": "API_TOKEN", "value": {"key": "api-token"}},
            ],
        },
        None,
    ),
]

RAW_CASES = [
    ("defaults", "chart", {}),
    (
        "unused-values",
        "chart",
        {
            "image": {"repository": "nginx", "tag": "1.27"},
            "imagePullSecrets": [{"name": "registry-credentials"}],
            "podAnnotations": {"example.com/owner": "ml-team"},
            "podSecurityContext": {"fsGroup": 1000},
            "container": {
                "entrypoint": ["/docker-entrypoint.sh"],
                "command": ["nginx"],
                "args": ["-g", "daemon off;"],
            },
            "nodeSelector": {"kubernetes.io/arch": "amd64"},
            "storageMounts": [
                {
                    "storage_path": {
                        "path": "storage://cluster/test-org/test-project/data"
                    },
                    "mount_path": {"path": "/data"},
                    "mode": {"mode": "rw"},
                }
            ],
            "service": {
                "labels": {"output-server": "true"},
                "ports": [{"name": "http", "containerPort": 8080}],
            },
            "ingress": {
                "enabled": True,
                "hosts": [
                    {
                        "host": "app.example.com",
                        "paths": [
                            {"path": "/", "pathType": "Prefix", "portName": "http"},
                            {"path": "/api", "pathType": "Exact", "portName": "http"},
                        ],
                    }
                ],
            },
        },
    ),
    (
        "service-disabled-ingress-without-hosts",
        "chart",
        {"service": {"enabled": False}, "ingress": {"enabled": True, "hosts": []}},
    ),
    ("fullname-override", "chart", {"fullnameOverride": "custom-name"}),
    ("name-override", "chart", {"nameOverride": "web"}),
    ("release-contains-chart-name", "custom-deployment", {}),
    (
        "extra-service-without-ingress",
        "chart",
        {
            "extraServices": [
                {
                    "name": "metrics",
                    "type": "NodePort",
                    "ports": [{"name": "metrics", "containerPort": 9090}],
                    "ingress": {"enabled": False},
                }
            ],
        },
    ),
    (
        "extra-service-on-long-fullname",
        "service-deployment",
        {
            "ingress": {
                "enabled": True,
                "hosts": [
                    {
                        "host": "app.example.com",
                        "paths": [
                            {"path": "/", "pathType": "Prefix", "portName": "http"}
                        ],
                    }
                ],
            },
            "extraServices": [
                {
                    "name": "grpc",
                    "ports": [{"name": "http", "containerPort": 80}],
                    "ingress": {
                        "enabled": True,
                        "hosts": [
                            {
                                "host": "grpc.example.com",
                                "paths": [
                                    {
                                        "path": "/",
                                        "pathType": "Prefix",
                                        "portName": "http",
                                    }
                                ],
                            }
                        ],
                    },
                }
            ],
        },
    ),
    (
        "rolling-update-and-long-progress-deadline",
        "chart",
        {
            "strategy": {
                "type": "RollingUpdate",
                "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
            },
            "progressDeadlineSeconds": 1000000,
        },
    ),
]


@pytest.fixture
def presets_available() -> dict[str, Preset]:
    return PRESETS


def kube_app_name(app_name: str) -> str:
    suffix = f"-{APP_ID[:8]}"
    prefix = f"{DEFAULT_ORG_NAME}-{DEFAULT_PROJECT_NAME}-{app_name}"
    return prefix[: MAX_KUBE_APP_NAME_LENGTH - len(suffix)] + suffix


def render(release_name: str, values_path: Path) -> str:
    assert HELM is not None, "helm is required to render the chart"
    rendered = subprocess.run(
        [
            HELM,
            "template",
            release_name,
            str(PROJECT_ROOT / CHART),
            "--namespace",
            NAMESPACE,
            "--kube-version",
            KUBE_VERSION,
            "--values",
            str(values_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return re.sub(r"\n\n+(---\n|\Z)", r"\n\1", rendered)


def test_every_app_on_the_chart_has_a_case() -> None:
    assert APPLICATIONS
    assert {app for app, *_ in CASES} == set(APPLICATIONS)


def test_every_golden_has_a_case() -> None:
    assert {
        path.relative_to(GOLDENS_PATH) for path in GOLDENS_PATH.glob("**/*.yaml")
    } <= {Path(app) / f"{case}.yaml" for app, case, *_ in CASES} | {
        Path("chart") / f"{case}.yaml" for case, *_ in RAW_CASES
    }


def assert_matches_golden(
    request: pytest.FixtureRequest, golden_path: Path, rendered: str
) -> None:
    if request.config.getoption("--update-goldens"):
        golden_path.parent.mkdir(parents=True, exist_ok=True)
        golden_path.write_text(rendered)
    assert golden_path.exists(), f"{golden_path} is missing, run make update-goldens"
    assert rendered == golden_path.read_text()


@pytest.mark.parametrize(
    ("app_name", "case", "inputs", "passed_config"),
    [pytest.param(*case, id=f"{case[0]}-{case[1]}") for case in CASES],
)
async def test_chart_render_matches_golden(
    setup_clients: Any,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    app_name: str,
    case: str,
    inputs: dict[str, Any],
    passed_config: str | None,
) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    app = APPLICATIONS[app_name]
    inputs_class = load_app_inputs(
        app["app_type"], app["app_package_name"], app["inputs"]["types_name"]
    )
    processor_class = load_app_preprocessor(
        app["app_type"], app["app_package_name"], app["inputs"]["processor"]
    )
    assert inputs_class is not None
    assert processor_class is not None

    release_name = kube_app_name(app_name)
    values = await processor_class(setup_clients).gen_extra_values(
        input_=inputs_class.model_validate(json.loads(json.dumps(inputs))),
        app_name=release_name,
        namespace=NAMESPACE,
        app_secrets_name=APP_SECRETS_NAME,
        app_id=APP_ID,
    )
    if passed_config:
        values["APOLO_PASSED_CONFIG"] = passed_config
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps(values))
    rendered = render(release_name, values_path)

    assert_matches_golden(request, GOLDENS_PATH / app_name / f"{case}.yaml", rendered)


@pytest.mark.parametrize(
    ("case", "release_app_name", "values"),
    [pytest.param(*case, id=case[0]) for case in RAW_CASES],
)
def test_chart_render_of_raw_values_matches_golden(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    case: str,
    release_app_name: str,
    values: dict[str, Any],
) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps(values))
    rendered = render(kube_app_name(release_app_name), values_path)

    assert_matches_golden(request, GOLDENS_PATH / "chart" / f"{case}.yaml", rendered)


@pytest.mark.parametrize(
    ("case", "release_app_name", "values"),
    [pytest.param(*case, id=case[0]) for case in RAW_CASES],
)
def test_rendered_object_names_are_unique(
    tmp_path: Path, case: str, release_app_name: str, values: dict[str, Any]
) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps(values))
    objects = [
        (document["kind"], document["metadata"]["name"])
        for document in yaml.safe_load_all(
            render(kube_app_name(release_app_name), values_path)
        )
        if document
    ]
    assert len(objects) == len(set(objects))


@pytest.mark.parametrize(
    ("extra_services", "error"),
    [
        (
            [{"ports": [{"name": "http", "containerPort": 80}]}],
            "extraServices[].name is required",
        ),
        (
            [
                {"name": "grpc", "ports": [{"name": "http", "containerPort": 80}]},
                {"name": "grpc", "ports": [{"name": "http", "containerPort": 80}]},
            ],
            "extraServices: duplicate name grpc",
        ),
        (
            [{"name": "a" * 62, "ports": [{"name": "http", "containerPort": 80}]}],
            f"extraServices[{'a' * 62}].name must be at most 61 characters",
        ),
        ([{"name": "grpc", "ports": []}], "extraServices[grpc].ports is required"),
        (
            [
                {
                    "name": "grpc",
                    "ports": [{"name": "http", "containerPort": 80}],
                    "ingress": {"enabled": True},
                }
            ],
            "extraServices[grpc].ingress.hosts is required",
        ),
    ],
)
def test_invalid_extra_services_fail_to_render(
    tmp_path: Path, extra_services: list[dict[str, Any]], error: str
) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps({"extraServices": extra_services}))
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        render(kube_app_name("chart"), values_path)
    assert error in exc_info.value.stderr


YAML_CHARACTERS = "x: 'y'\n- \"z\" #{w}\n---\nkind: v"
PLAIN = "plain"
NUMBER = "8080"


def render_objects(tmp_path: Path, values: dict[str, Any]) -> list[dict[str, Any]]:
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps(values))
    return [
        document
        for document in yaml.safe_load_all(render(kube_app_name("chart"), values_path))
        if document
    ]


def render_notes(tmp_path: Path, values: dict[str, Any]) -> str:
    assert HELM is not None, "helm is required to render the chart"
    chart = tmp_path / "chart"
    shutil.copytree(PROJECT_ROOT / CHART, chart)
    shutil.copy(chart / "templates/NOTES.txt", chart / "notes-src.txt")
    (chart / "templates/zz-notes.yaml").write_text(
        'notes: {{ tpl (.Files.Get "notes-src.txt") . | toJson }}\n'
    )
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps(values))
    rendered = subprocess.run(
        [
            HELM,
            "template",
            kube_app_name("chart"),
            str(chart),
            "--namespace",
            NAMESPACE,
            "--kube-version",
            KUBE_VERSION,
            "--values",
            str(values_path),
            "--show-only",
            "templates/zz-notes.yaml",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return yaml.safe_load(rendered)["notes"]


def find_object(
    objects: list[dict[str, Any]], kind: str, module: str | None = None
) -> dict[str, Any]:
    [found] = [
        item
        for item in objects
        if item["kind"] == kind
        and item["metadata"].get("labels", {}).get("module") == module
    ]
    return found


def replace_value(values: Any, old: str, new: str) -> Any:
    if isinstance(values, dict):
        return {
            replace_value(key, old, new): replace_value(value, old, new)
            for key, value in values.items()
        }
    if isinstance(values, list):
        return [replace_value(item, old, new) for item in values]
    return new if values == old else values


def main_container(objects: list[dict[str, Any]]) -> dict[str, Any]:
    return find_object(objects, "Deployment")["spec"]["template"]["spec"]["containers"][
        0
    ]


def extra_container(objects: list[dict[str, Any]]) -> dict[str, Any]:
    return find_object(objects, "Deployment", "extra-deployment")["spec"]["template"][
        "spec"
    ]["containers"][0]


def extra_deployment(**fields: Any) -> dict[str, Any]:
    return {"extraDeployment": {"enabled": True, **fields}}


def extra_service(**fields: Any) -> dict[str, Any]:
    return {
        "service": {"enabled": False},
        "extraServices": [
            {"name": "grpc", "ports": [{"name": "grpc", "containerPort": 9000}]}
            | fields
        ],
    }


def extra_ingress(**fields: Any) -> dict[str, Any]:
    path = {"path": "/", "pathType": "Prefix", "portName": "grpc"} | fields
    return extra_service(
        ingress={
            "enabled": True,
            "className": "traefik",
            "hosts": [{"host": "grpc.example.com", "paths": [path]}],
        }
    )


def main_ingress(**fields: Any) -> dict[str, Any]:
    path = {"path": "/", "pathType": "Prefix", "portName": "http"} | fields
    return {
        "ingress": {
            "enabled": True,
            "className": "traefik",
            "hosts": [{"host": "app.example.com", "paths": [path]}],
        }
    }


Y = YAML_CHARACTERS
SCALAR_CASES = [
    (
        "env-name",
        {"container": {"env": [{"name": Y, "value": "1"}]}},
        lambda objects: main_container(objects)["env"][0]["name"],
        Y,
    ),
    (
        "container-port-name",
        {"service": {"enabled": True, "ports": [{"name": Y, "containerPort": 80}]}},
        lambda objects: main_container(objects)["ports"][0]["name"],
        Y,
    ),
    (
        "service-port-name",
        {"service": {"enabled": True, "ports": [{"name": Y, "containerPort": 80}]}},
        lambda objects: find_object(objects, "Service")["spec"]["ports"][0]["name"],
        Y,
    ),
    (
        "service-target-port",
        {"service": {"enabled": True, "ports": [{"name": Y, "containerPort": 80}]}},
        lambda objects: find_object(objects, "Service")["spec"]["ports"][0][
            "targetPort"
        ],
        Y,
    ),
    (
        "service-type",
        {"service": {"enabled": True, "type": Y}},
        lambda objects: find_object(objects, "Service")["spec"]["type"],
        Y,
    ),
    (
        "image-repository",
        {"image": {"repository": Y, "tag": "1"}},
        lambda objects: main_container(objects)["image"],
        f"{Y}:1",
    ),
    (
        "image-tag",
        {"image": {"repository": "nginx", "tag": Y}},
        lambda objects: main_container(objects)["image"],
        f"nginx:{Y}",
    ),
    (
        "image-number-tag",
        {"image": {"repository": "nginx", "tag": 3}},
        lambda objects: main_container(objects)["image"],
        "nginx:3",
    ),
    (
        "extra-deployment-image-number-tag",
        extra_deployment(image={"repository": "nginx", "tag": 3}),
        lambda objects: extra_container(objects)["image"],
        "nginx:3",
    ),
    (
        "image-digest",
        {"image": {"repository": "nginx", "digest": Y}},
        lambda objects: main_container(objects)["image"],
        f"nginx@{Y}",
    ),
    (
        "image-pull-policy",
        {"image": {"repository": "nginx", "pullPolicy": Y}},
        lambda objects: main_container(objects)["imagePullPolicy"],
        Y,
    ),
    (
        "config-map-key",
        {"configMap": {"enabled": True, "name": "config", "data": {Y: "v"}}},
        lambda objects: list(find_object(objects, "ConfigMap")["data"]),
        [Y],
    ),
    (
        "config-map-name",
        {"configMap": {"enabled": True, "name": Y, "data": {"k": "v"}}},
        lambda objects: find_object(objects, "ConfigMap")["metadata"]["name"],
        Y,
    ),
    (
        "pvc-storage-class",
        {
            "persistentVolumeClaims": [
                {"name": "data", "size": "1Gi", "storageClassName": Y}
            ]
        },
        lambda objects: find_object(objects, "PersistentVolumeClaim")["spec"][
            "storageClassName"
        ],
        Y,
    ),
    (
        "application-label",
        {"labels": {"application": Y}},
        lambda objects: find_object(objects, "Deployment")["metadata"]["labels"][
            "application"
        ],
        Y,
    ),
    (
        "preset-label",
        {"preset_name": Y},
        lambda objects: find_object(objects, "Deployment")["spec"]["template"][
            "metadata"
        ]["labels"]["platform.apolo.us/preset"],
        Y,
    ),
    (
        "name-override",
        {"nameOverride": Y},
        lambda objects: find_object(objects, "Deployment")["metadata"]["labels"][
            "app.kubernetes.io/name"
        ],
        Y,
    ),
    (
        "fullname-override",
        {"fullnameOverride": Y},
        lambda objects: find_object(objects, "Deployment")["metadata"]["name"],
        Y,
    ),
    (
        "storage-mounts",
        {"storageMounts": [{"path": Y}], "podAnnotations": {"a": "b"}},
        lambda objects: find_object(objects, "Deployment")["spec"]["template"][
            "metadata"
        ]["annotations"]["platform.apolo.us/inject-storage"],
        json.dumps([{"path": Y}], separators=(",", ":")),
    ),
    (
        "ingress-class",
        main_ingress() | {"ingress": main_ingress()["ingress"] | {"className": Y}},
        lambda objects: find_object(objects, "Ingress")["spec"]["ingressClassName"],
        Y,
    ),
    (
        "ingress-path",
        main_ingress(path=Y),
        lambda objects: find_object(objects, "Ingress")["spec"]["rules"][0]["http"][
            "paths"
        ][0]["path"],
        Y,
    ),
    (
        "ingress-path-type",
        main_ingress(pathType=Y),
        lambda objects: find_object(objects, "Ingress")["spec"]["rules"][0]["http"][
            "paths"
        ][0]["pathType"],
        Y,
    ),
    (
        "ingress-port-name",
        main_ingress(portName=Y),
        lambda objects: find_object(objects, "Ingress")["spec"]["rules"][0]["http"][
            "paths"
        ][0]["backend"]["service"]["port"]["name"],
        Y,
    ),
    (
        "extra-deployment-env-name",
        extra_deployment(container={"env": [{"name": Y, "value": "1"}]}),
        lambda objects: extra_container(objects)["env"][0]["name"],
        Y,
    ),
    (
        "extra-deployment-image",
        extra_deployment(image={"repository": Y, "tag": "1"}),
        lambda objects: extra_container(objects)["image"],
        f"{Y}:1",
    ),
    (
        "extra-deployment-pull-policy",
        extra_deployment(image={"repository": "nginx", "pullPolicy": Y}),
        lambda objects: extra_container(objects)["imagePullPolicy"],
        Y,
    ),
    (
        "extra-deployment-port-name",
        extra_deployment(
            service={"enabled": True, "ports": [{"name": Y, "containerPort": 80}]}
        ),
        lambda objects: extra_container(objects)["ports"][0]["name"],
        Y,
    ),
    (
        "extra-deployment-service-port-name",
        extra_deployment(
            service={"enabled": True, "ports": [{"name": Y, "containerPort": 80}]}
        ),
        lambda objects: find_object(objects, "Service", "extra-deployment")["spec"][
            "ports"
        ][0]["name"],
        Y,
    ),
    (
        "extra-deployment-service-type",
        extra_deployment(service={"enabled": True, "type": Y}),
        lambda objects: find_object(objects, "Service", "extra-deployment")["spec"][
            "type"
        ],
        Y,
    ),
    (
        "extra-deployment-config-map-key",
        extra_deployment(configMap={"enabled": True, "data": {Y: "v"}}),
        lambda objects: list(
            find_object(objects, "ConfigMap", "extra-deployment")["data"]
        ),
        [Y],
    ),
    (
        "extra-deployment-config-map-name",
        extra_deployment(configMap={"enabled": True, "name": Y, "data": {"k": "v"}}),
        lambda objects: find_object(objects, "ConfigMap", "extra-deployment")[
            "metadata"
        ]["name"],
        Y,
    ),
    (
        "extra-deployment-name-override",
        extra_deployment(nameOverride=Y),
        lambda objects: find_object(objects, "Deployment", "extra-deployment")[
            "metadata"
        ]["name"],
        Y,
    ),
    (
        "extra-service-type",
        extra_service(type=Y),
        lambda objects: find_object(objects, "Service")["spec"]["type"],
        Y,
    ),
    (
        "extra-service-port-name",
        extra_service(ports=[{"name": Y, "containerPort": 9000}]),
        lambda objects: find_object(objects, "Service")["spec"]["ports"][0]["name"],
        Y,
    ),
    (
        "extra-service-name",
        extra_service(name=Y),
        lambda objects: find_object(objects, "Service")["metadata"]["name"].endswith(
            f"-{Y}"
        ),
        True,
    ),
    (
        "extra-service-ingress-class",
        extra_service(
            ingress={
                "enabled": True,
                "className": Y,
                "hosts": [
                    {
                        "host": "grpc.example.com",
                        "paths": [
                            {"path": "/", "pathType": "Prefix", "portName": "grpc"}
                        ],
                    }
                ],
            }
        ),
        lambda objects: find_object(objects, "Ingress")["spec"]["ingressClassName"],
        Y,
    ),
    (
        "extra-service-ingress-path",
        extra_ingress(path=Y),
        lambda objects: find_object(objects, "Ingress")["spec"]["rules"][0]["http"][
            "paths"
        ][0]["path"],
        Y,
    ),
    (
        "extra-service-ingress-path-type",
        extra_ingress(pathType=Y),
        lambda objects: find_object(objects, "Ingress")["spec"]["rules"][0]["http"][
            "paths"
        ][0]["pathType"],
        Y,
    ),
    (
        "extra-service-ingress-port-name",
        extra_ingress(portName=Y),
        lambda objects: find_object(objects, "Ingress")["spec"]["rules"][0]["http"][
            "paths"
        ][0]["backend"]["service"]["port"]["name"],
        Y,
    ),
]


@pytest.mark.parametrize(
    ("values", "field", "expected"),
    [pytest.param(*case[1:], id=case[0]) for case in SCALAR_CASES],
)
def test_yaml_characters_in_values_render_as_one_scalar(
    tmp_path: Path,
    values: dict[str, Any],
    field: Any,
    expected: Any,
) -> None:
    objects = render_objects(tmp_path, values)
    plain = render_objects(tmp_path, replace_value(values, Y, PLAIN))

    assert [item["kind"] for item in objects] == [item["kind"] for item in plain]
    assert field(objects) == expected


def hpa_target(objects: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = find_object(objects, "HorizontalPodAutoscaler")["spec"]["metrics"]
    return metrics[0]["resource"]["target"] if metrics else {}


def autoscaling(**fields: Any) -> dict[str, Any]:
    return {
        "autoscaling": {
            "enabled": True,
            "minReplicas": 1,
            "maxReplicas": 2,
            "target_cpu_utilization_percentage": 80,
        }
        | fields
    }


NUMBER_CASES = [
    (
        "container-port",
        {"service": {"enabled": True, "ports": [{"name": "http", "containerPort": Y}]}},
        lambda objects: main_container(objects)["ports"][0],
        "containerPort",
        "service.ports[].containerPort",
    ),
    (
        "service-port",
        {"service": {"enabled": True, "ports": [{"name": "http", "containerPort": Y}]}},
        lambda objects: find_object(objects, "Service")["spec"]["ports"][0],
        "port",
        "service.ports[].containerPort",
    ),
    (
        "replicas",
        {"replicaCount": Y},
        lambda objects: find_object(objects, "Deployment")["spec"],
        "replicas",
        "replicaCount",
    ),
    (
        "autoscaling-min-replicas",
        autoscaling(minReplicas=Y),
        lambda objects: find_object(objects, "HorizontalPodAutoscaler")["spec"],
        "minReplicas",
        "autoscaling.minReplicas",
    ),
    (
        "autoscaling-max-replicas",
        autoscaling(maxReplicas=Y),
        lambda objects: find_object(objects, "HorizontalPodAutoscaler")["spec"],
        "maxReplicas",
        "autoscaling.maxReplicas",
    ),
    (
        "autoscaling-cpu",
        autoscaling(target_cpu_utilization_percentage=Y),
        hpa_target,
        "averageUtilization",
        "autoscaling.target_cpu_utilization_percentage",
    ),
    (
        "autoscaling-memory",
        autoscaling(
            target_cpu_utilization_percentage=None,
            target_memory_utilization_percentage=Y,
        ),
        hpa_target,
        "averageUtilization",
        "autoscaling.target_memory_utilization_percentage",
    ),
    (
        "extra-deployment-replicas",
        extra_deployment(replicaCount=Y),
        lambda objects: find_object(objects, "Deployment", "extra-deployment")["spec"],
        "replicas",
        "extraDeployment.replicaCount",
    ),
    (
        "extra-deployment-container-port",
        extra_deployment(
            service={"enabled": True, "ports": [{"name": "http", "containerPort": Y}]}
        ),
        lambda objects: extra_container(objects)["ports"][0],
        "containerPort",
        "extraDeployment.service.ports[].containerPort",
    ),
    (
        "extra-deployment-service-port",
        extra_deployment(
            service={"enabled": True, "ports": [{"name": "http", "containerPort": Y}]}
        ),
        lambda objects: find_object(objects, "Service", "extra-deployment")["spec"][
            "ports"
        ][0],
        "port",
        "extraDeployment.service.ports[].containerPort",
    ),
    (
        "extra-service-port",
        extra_service(ports=[{"name": "grpc", "containerPort": Y}]),
        lambda objects: find_object(objects, "Service")["spec"]["ports"][0],
        "port",
        "extraServices[].ports[].containerPort",
    ),
    (
        "extra-service-target-port",
        extra_service(ports=[{"name": "grpc", "containerPort": Y}]),
        lambda objects: find_object(objects, "Service")["spec"]["ports"][0],
        "targetPort",
        "extraServices[].ports[].containerPort",
    ),
]


@pytest.mark.parametrize("number", [8080, 8080.0, "8080"], ids=["int", "float", "str"])
@pytest.mark.parametrize(
    ("values", "parent", "key"),
    [pytest.param(*case[1:4], id=case[0]) for case in NUMBER_CASES],
)
def test_integer_values_render_as_integers(
    tmp_path: Path, values: dict[str, Any], parent: Any, key: str, number: Any
) -> None:
    objects = render_objects(tmp_path, replace_value(values, Y, number))

    assert parent(objects)[key] == 8080


@pytest.mark.parametrize(
    "value",
    [Y, 1.5, True, "08", "010", "9" * 20, 1e20],
    ids=["text", "fraction", "bool", "leading-zero", "octal", "long", "large-float"],
)
@pytest.mark.parametrize(
    ("values", "name"),
    [pytest.param(case[1], case[4], id=case[0]) for case in NUMBER_CASES],
)
def test_values_that_are_not_integers_fail_to_render(
    tmp_path: Path, values: dict[str, Any], name: str, value: Any
) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps(replace_value(values, Y, value)))
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        render(kube_app_name("chart"), values_path)
    assert f"{name} must be an integer" in exc_info.value.stderr


@pytest.mark.parametrize(
    ("values", "parent", "key"),
    [pytest.param(*case[1:4], id=case[0]) for case in NUMBER_CASES],
)
def test_null_integer_values_are_left_out(
    tmp_path: Path, values: dict[str, Any], parent: Any, key: str
) -> None:
    objects = render_objects(tmp_path, replace_value(values, Y, None))

    assert key not in parent(objects)


@pytest.mark.parametrize(
    "docker_config",
    ['e30=" \n', "e30", "{}", "e30é=", "\n", "\r\n"],
    ids=["quote", "no-padding", "json", "non-ascii", "newline-only", "crlf-only"],
)
def test_docker_config_that_is_not_base64_fails_to_render(
    tmp_path: Path, docker_config: str
) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(json.dumps({"dockerconfigjson": docker_config}))
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        render(kube_app_name("chart"), values_path)
    assert "dockerconfigjson must be base64" in exc_info.value.stderr


@pytest.mark.parametrize(
    "docker_config",
    [
        DOCKER_CONFIG,
        f"{DOCKER_CONFIG[:40]}\n{DOCKER_CONFIG[40:]}\n",
        f"{DOCKER_CONFIG[:40]}\r\n{DOCKER_CONFIG[40:]}",
    ],
    ids=["one-line", "wrapped", "wrapped-crlf"],
)
def test_docker_config_renders_one_secret(tmp_path: Path, docker_config: str) -> None:
    secrets = [
        item
        for item in render_objects(tmp_path, {"dockerconfigjson": docker_config})
        if item["kind"] == "Secret"
    ]
    assert [secret["data"][".dockerconfigjson"] for secret in secrets] == [
        DOCKER_CONFIG
    ]


class UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node: Any, *args: Any, **kwargs: Any) -> Any:
        keys = [self.construct_object(key) for key, _ in node.value]
        assert len(keys) == len(set(keys)), f"duplicate keys in {keys}"
        return super().construct_mapping(node, *args, **kwargs)


def test_goldens_have_no_duplicate_keys() -> None:
    for path in GOLDENS_PATH.glob("**/*.yaml"):
        list(yaml.load_all(path.read_text(), Loader=UniqueKeyLoader))


def test_pod_labels_appear_once_and_chart_labels_win(tmp_path: Path) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(
        json.dumps(
            {
                "preset_name": "cpu-small",
                "podLabels": {
                    "platform.apolo.us/preset": "other",
                    "platform.apolo.us/component": "app",
                    "module": "other",
                    "app.kubernetes.io/instance": "other",
                    "app.kubernetes.io/name": "other",
                    "team": "ml",
                },
            }
        )
    )
    objects = [
        item
        for item in yaml.load_all(
            render(kube_app_name("chart"), values_path), Loader=UniqueKeyLoader
        )
        if item
    ]
    labels = find_object(objects, "Deployment")["spec"]["template"]["metadata"][
        "labels"
    ]
    assert labels["platform.apolo.us/preset"] == "cpu-small"
    assert labels["platform.apolo.us/component"] == "app"
    assert labels["team"] == "ml"
    assert labels["module"] == "main-app"
    assert labels["app.kubernetes.io/instance"] == kube_app_name("chart")
    assert labels["app.kubernetes.io/name"] == "custom-deployment"


@pytest.mark.parametrize(
    ("autoscaling", "expected"),
    [
        ({"min_replicas": 2, "max_replicas": 5}, (2, 5)),
        ({"minReplicas": 3, "maxReplicas": 4}, (3, 4)),
        (
            {"min_replicas": 2, "max_replicas": 5, "minReplicas": 3, "maxReplicas": 4},
            (2, 5),
        ),
        ({}, (1, 100)),
    ],
    ids=["form-keys", "chart-keys", "form-keys-win", "defaults"],
)
def test_hpa_takes_replicas_from_the_form(
    tmp_path: Path, autoscaling: dict[str, Any], expected: tuple[int, int]
) -> None:
    objects = render_objects(tmp_path, {"autoscaling": {"enabled": True} | autoscaling})
    spec = find_object(objects, "HorizontalPodAutoscaler")["spec"]
    assert (spec["minReplicas"], spec["maxReplicas"]) == expected


def test_form_replicas_that_are_not_integers_fail_to_render(tmp_path: Path) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(
        json.dumps({"autoscaling": {"enabled": True, "min_replicas": "two"}})
    )
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        render(kube_app_name("chart"), values_path)
    assert "autoscaling.min_replicas must be an integer" in exc_info.value.stderr


def test_helm_test_pod_calls_the_first_service_port(tmp_path: Path) -> None:
    objects = render_objects(
        tmp_path,
        {
            "service": {
                "ports": [
                    {"name": "web", "containerPort": 3000},
                    {"name": "grpc", "containerPort": 9000},
                ]
            }
        },
    )
    pod = find_object(objects, "Pod")
    assert pod["spec"]["containers"][0]["args"] == [
        f"{kube_app_name('chart')}-custom-deployment:3000"
    ]


@pytest.mark.parametrize(
    "service",
    [{"enabled": False}, {"ports": []}, {"ports": [{"name": "http"}]}],
    ids=["service-disabled", "no-ports", "port-without-number"],
)
def test_helm_test_pod_is_left_out_without_a_service_port(
    tmp_path: Path, service: dict[str, Any]
) -> None:
    objects = render_objects(tmp_path, {"service": service})
    assert "Pod" not in [item["kind"] for item in objects]


def test_entrypoint_is_not_rendered(tmp_path: Path) -> None:
    objects = render_objects(
        tmp_path,
        {
            "container": {"entrypoint": ["/start.sh"]},
            "extraDeployment": {
                "enabled": True,
                "container": {"entrypoint": ["/start.sh"]},
            },
        },
    )
    assert "entrypoint" not in main_container(objects)
    assert "entrypoint" not in extra_container(objects)


@pytest.mark.parametrize(
    ("pod_annotations", "expected"),
    [
        ({}, {"platform.apolo.us/inject-storage": '[{"path":"/data"}]'}),
        (
            {"example.com/owner": "ml-team"},
            {
                "example.com/owner": "ml-team",
                "platform.apolo.us/inject-storage": '[{"path":"/data"}]',
            },
        ),
        (
            {"platform.apolo.us/inject-storage": "[]"},
            {"platform.apolo.us/inject-storage": "[]"},
        ),
        (
            {"platform.apolo.us/inject-storage": ""},
            {"platform.apolo.us/inject-storage": ""},
        ),
    ],
    ids=[
        "no-pod-annotations",
        "with-pod-annotations",
        "pod-annotation-wins",
        "empty-pod-annotation-wins",
    ],
)
def test_storage_mounts_render_as_one_string_annotation(
    tmp_path: Path, pod_annotations: dict[str, str], expected: dict[str, str]
) -> None:
    objects = render_objects(
        tmp_path,
        {"storageMounts": [{"path": "/data"}], "podAnnotations": pod_annotations},
    )
    template = find_object(objects, "Deployment")["spec"]["template"]
    assert template["metadata"]["annotations"] == expected


@pytest.mark.parametrize("hosts", [[], None], ids=["empty-hosts", "null-hosts"])
def test_ingress_without_hosts_is_left_out(tmp_path: Path, hosts: Any) -> None:
    objects = render_objects(tmp_path, {"ingress": {"enabled": True, "hosts": hosts}})
    assert "Ingress" not in [item["kind"] for item in objects]


@pytest.mark.parametrize(
    ("service", "kinds"),
    [({"enabled": True}, {"Service", "Ingress"}), ({"enabled": False}, set())],
    ids=["service-on", "service-off"],
)
def test_ingress_needs_the_service(
    tmp_path: Path, service: dict[str, Any], kinds: set[str]
) -> None:
    objects = render_objects(tmp_path, {"service": service} | main_ingress())
    assert {item["kind"] for item in objects} & {"Service", "Ingress"} == kinds


def test_extra_deployment_pod_labels_agree_with_the_selector(tmp_path: Path) -> None:
    values_path = tmp_path / "values.json"
    values_path.write_text(
        json.dumps(
            extra_deployment(
                podLabels={
                    "module": "other",
                    "app.kubernetes.io/name": "other",
                    "application": "worker",
                    "team": "ml",
                }
            )
        )
    )
    objects = [
        item
        for item in yaml.load_all(
            render(kube_app_name("chart"), values_path), Loader=UniqueKeyLoader
        )
        if item
    ]
    deployment = find_object(objects, "Deployment", "extra-deployment")
    labels = deployment["spec"]["template"]["metadata"]["labels"]
    for key, value in deployment["spec"]["selector"]["matchLabels"].items():
        assert labels[key] == value
    assert labels["application"] == "worker"
    assert labels["team"] == "ml"


@pytest.mark.parametrize(
    ("service", "shown"),
    [({"enabled": True}, True), ({"enabled": False}, False)],
    ids=["service-on", "service-off"],
)
def test_notes_print_the_ingress_url_only_when_the_ingress_renders(
    tmp_path: Path, service: dict[str, Any], *, shown: bool
) -> None:
    notes = render_notes(tmp_path, {"service": service} | main_ingress())
    assert ("http://app.example.com/" in notes) is shown


@pytest.mark.parametrize("service_type", ["ClusterIP", "NodePort", "LoadBalancer"])
@pytest.mark.parametrize(
    "ingress", [{}, main_ingress()], ids=["no-ingress", "ingress-on"]
)
def test_notes_without_the_service_port_forward_to_the_pod(
    tmp_path: Path, service_type: str, ingress: dict[str, Any]
) -> None:
    values = {"service": {"enabled": False, "type": service_type}} | ingress
    notes = render_notes(tmp_path, values)
    assert "port-forward" in notes
    assert "app.example.com" not in notes
    assert "$NODE_PORT" not in notes
    assert "$SERVICE_IP" not in notes


def test_notes_port_forward_selects_only_the_main_deployment_pod(
    tmp_path: Path,
) -> None:
    notes = render_notes(tmp_path, extra_deployment())
    selector = f"instance={kube_app_name('chart')},module=main-app"
    assert selector in notes


@pytest.mark.parametrize(
    "service",
    [{"ports": []}, {"ports": [{"name": "http"}]}, {"enabled": False, "ports": []}],
    ids=["no-ports", "port-without-number", "service-off-no-ports"],
)
def test_notes_leave_out_the_port_forward_without_a_container_port(
    tmp_path: Path, service: dict[str, Any]
) -> None:
    notes = render_notes(tmp_path, {"service": service})
    assert "port-forward" not in notes
    assert "CONTAINER_PORT" not in notes


def test_notes_for_a_load_balancer_print_the_first_service_port(
    tmp_path: Path,
) -> None:
    notes = render_notes(
        tmp_path,
        {
            "service": {
                "type": "LoadBalancer",
                "ports": [
                    {"name": "web", "containerPort": 3000},
                    {"name": "grpc", "containerPort": 9000},
                ],
            }
        },
    )
    assert "echo http://$SERVICE_IP:3000\n" in notes
