import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from apolo_app_types_fixtures.constants import (
    DEFAULT_CLUSTER_NAME,
    DEFAULT_ORG_NAME,
    DEFAULT_PROJECT_NAME,
)
from apolo_apps_triton.types import TritonAppInputs
from apolo_sdk._url_utils import uri_from_cli

from apolo_app_types.protocols.common import (
    CUSTOM_VALIDATORS,
    X_CUSTOM_VALIDATORS_FIELD_NAME,
)

from .test_input_generation import (
    PROJECT_ROOT,
    PROJECT_ROOT_PATHS,
    UNSAFE_STORAGE_PATHS,
)


SCHEMA_PATH = (
    Path(__file__).parents[3] / "src/apolo_apps_triton/schemas/TritonAppInputs.json"
)


@pytest.fixture(scope="module")
def schema():
    return json.loads(SCHEMA_PATH.read_text())


@pytest.fixture
def storage_client():
    client = MagicMock()
    client.config.cluster_name = DEFAULT_CLUSTER_NAME
    client.config.org_name = DEFAULT_ORG_NAME
    client.config.project_name = DEFAULT_PROJECT_NAME
    client.parse.str_to_uri = MagicMock(
        side_effect=lambda path, *, allowed_schemes: uri_from_cli(
            path,
            DEFAULT_PROJECT_NAME,
            DEFAULT_CLUSTER_NAME,
            DEFAULT_ORG_NAME,
            allowed_schemes=allowed_schemes,
        )
    )
    client.storage.stat = AsyncMock()
    return client


async def validate_hf_cache(schema, client, path):
    errors = []
    for spec in schema["properties"]["hf_cache"].get(
        X_CUSTOM_VALIDATORS_FIELD_NAME, []
    ):
        for name, config in spec.items():
            errors.extend(
                await CUSTOM_VALIDATORS[name](
                    {"files_path": {"path": path}},
                    config,
                    cluster_name=DEFAULT_CLUSTER_NAME,
                    path=["hf_cache"],
                    apolo_client=client,
                )
            )
    return errors


def test_schema_file_matches_the_types(schema):
    assert TritonAppInputs.model_json_schema() == schema


@pytest.mark.parametrize("path", PROJECT_ROOT_PATHS)
async def test_hugging_face_cache_at_the_project_root_fails_the_schema(
    schema, storage_client, path
):
    errors = await validate_hf_cache(schema, storage_client, path)

    assert [error.message for error in errors] == [
        f"Storage path '{path}' is the root of a project. "
        "Choose a subfolder of the project, e.g. storage:models."
    ]
    assert errors[0].path == ["hf_cache"]


@pytest.mark.parametrize(
    "path",
    [
        f"storage://{DEFAULT_CLUSTER_NAME}/{DEFAULT_ORG_NAME}/other-project/hf",
        f"{PROJECT_ROOT}/../other-project/hf",
    ],
)
async def test_hugging_face_cache_outside_the_project_fails_the_schema(
    schema, storage_client, path
):
    errors = await validate_hf_cache(schema, storage_client, path)

    assert len(errors) == 1
    assert f"must be in project '{DEFAULT_PROJECT_NAME}'" in errors[0].message


@pytest.mark.parametrize("path", UNSAFE_STORAGE_PATHS)
async def test_unsafe_hugging_face_cache_paths_fail_the_schema(
    schema, storage_client, path
):
    errors = await validate_hf_cache(schema, storage_client, path)

    assert len(errors) == 1
    assert errors[0].path == ["hf_cache"]


@pytest.mark.parametrize(
    "path",
    [
        "storage:.apps/hugging-face-cache",
        "storage:hf cache/моделі",
        f"{PROJECT_ROOT}/hf-cache",
    ],
)
async def test_hugging_face_cache_in_a_project_subfolder_passes_the_schema(
    schema, storage_client, path
):
    assert await validate_hf_cache(schema, storage_client, path) == []
    storage_client.storage.stat.assert_not_awaited()
