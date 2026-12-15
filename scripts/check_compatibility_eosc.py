"""Import published AI4EOSC compatibility results without running inference."""

from __future__ import annotations

from argparse import ArgumentParser
from functools import partial

import httpx
from packaging.version import Version
from pydantic import BaseModel, TypeAdapter

from backoffice.check_compatibility import check_tool_compatibility
from backoffice.compatibility import ToolCompatibilityReport

LOADER_URL = "https://raw.githubusercontent.com/ai4os/ai4os-ai4life-loader/main"
RESULTS_URL = f"{LOADER_URL}/models/filtered_models.json"
FAILED_RESULTS_URL = f"{LOADER_URL}/models/failed_models.json"


class CompatibleModel(BaseModel):
    collection_id: str
    version: str
    sha256: str


class IncompatibleModel(BaseModel):
    status: str
    stage: str
    """at what testing stage the model failed, e.g. "filter", "prediction test"""
    reason: str
    """explanation of why the model is incompatible"""
    checked: str
    """date when the model was checked"""
    loader_version: str
    """version of the loader used"""
    version: str
    """version of the model"""
    source: str
    """URL to the model's source"""
    sha256: str
    """SHA-256 of the model's bioimageio.yaml file"""


def check_compatibility_eosc_impl(
    item_id: str,
    version: str,
    source: str,
    sha256: str,
    *,
    compatible_models: set[tuple[str, str, str]],
    incompatible_models: dict[tuple[str, str, str], IncompatibleModel],
) -> ToolCompatibilityReport:
    if (item_id, version, sha256) in compatible_models:
        return ToolCompatibilityReport(
            status="passed",
            score=1.0,
            error=None,
            details=f"Model is listed as AI4EOSC compatible in {RESULTS_URL}. ",
        )
    elif (model := incompatible_models.get((item_id, version, sha256))) is not None:
        try:
            return ToolCompatibilityReport(
                status="not-applicable"
                if model.status == "not supported"
                else "failed",
                score=0.0,
                error=model.reason,
                details=f"Filtered out/failed in stage: {model.stage}\nLast checked on {model.checked}\nsee {FAILED_RESULTS_URL}",
            )
        except Exception as e:
            return ToolCompatibilityReport(
                status="failed",
                score=0.0,
                error="Failed to create compatibility report for incompatible model.",
                details=f"Creating compatiblity report failed with: {e}",
            )

    else:
        return ToolCompatibilityReport(
            status="failed",
            score=0.0,
            error="Model version and RDF SHA-256 are not listed as AI4EOSC compatibile.",
            details=f"Model is not listed in either {RESULTS_URL} or {FAILED_RESULTS_URL}. ",
        )


def check_compatibility_eosc(id_startswith: str = "") -> None:
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        tool_version = str(
            Version(client.get(f"{LOADER_URL}/VERSION").raise_for_status().text.strip())
        )
        compatible_models = TypeAdapter(dict[str, CompatibleModel]).validate_json(
            client.get(RESULTS_URL).raise_for_status().content
        )
        incompatible_models = TypeAdapter(dict[str, IncompatibleModel]).validate_json(
            client.get(FAILED_RESULTS_URL).raise_for_status().content
        )

    compatible_models = {
        (model.collection_id, model.version, model.sha256)
        for model in compatible_models.values()
    }
    incompatible_models = {
        (f"bioimage-io/{k}", model.version, model.sha256): model
        for k, model in incompatible_models.items()
    }
    check_tool_compatibility(
        tool_name="eosc",
        tool_version=tool_version,
        check_tool_compatibility_impl=partial(
            check_compatibility_eosc_impl,
            compatible_models=compatible_models,
            incompatible_models=incompatible_models,
        ),
        applicable_types={"model"},
        id_startswith=id_startswith,
        overwrite=True,
    )


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    _ = parser.add_argument("--id-startswith", default="", help="Filter by ID prefix")
    args = parser.parse_args()
    check_compatibility_eosc(id_startswith=args.id_startswith)
