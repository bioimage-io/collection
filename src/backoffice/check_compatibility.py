"""check compatibility of tools against resources in the index.json"""

import json
import shutil
import traceback
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from .utils_pure import get_tool_report_path

try:
    from tqdm import tqdm
except ImportError:
    tqdm = list


if TYPE_CHECKING:
    from .compatibility import ToolCompatibilityReport
    from .compatibility_pure import (
        ToolCompatibilityReportDict,
    )


ItemId = str
ItemVersion = str
Url = str
Sha256 = str


def check_tool_compatibility(
    tool_name: str,
    tool_version: str,
    *,
    index_path: Path = Path("index.json"),
    check_tool_compatibility_impl: Callable[
        [ItemId, ItemVersion, Url, Sha256],
        "ToolCompatibilityReport | ToolCompatibilityReportDict",
    ],
    applicable_types: set[str],
    id_startswith: str = "",
    overwrite: bool = False,
):
    """helper to implement tool compatibility checks

    Args:
        tool_name: name of the tool (without version), e.g. "ilastik"
        tool_version: version of the tool, e.g. "1.4"
        index_path: Path to the `index.json` file.
        check_tool_compatibility_impl:
            Function accepting two positional arguments:
            URL to an rdf.yaml, SHA-256 of that rdf.yaml.
            And returning a compatibility report.
        applicable_types: Set of resource types
            **check_tool_compatibility_impl** is applicable to.
        overwrite: Refresh existing reports, e.g. when importing external results.
    """
    with index_path.open() as f:
        items = json.load(f)["items"]

    filtered_items = [
        item
        for item in items
        if item["type"] in applicable_types and item["id"].startswith(id_startswith)
    ]
    print(f"found {len(filtered_items)} starting with '{id_startswith}'")

    processed = 0
    limit_reached = False
    disk_full = False
    for item in tqdm(filtered_items):
        for version in item["versions"]:
            rdf_url = version["source"]
            sha256 = version["sha256"]

            report_path = get_tool_report_path(
                item["id"], version["version"], tool_name, tool_version
            )
            if report_path.exists() and not overwrite:
                logger.info("found existing report at {}", report_path)
                continue

            try:
                report = check_tool_compatibility_impl(
                    item["id"], version["version"], rdf_url, sha256
                )
            except Exception as e:
                traceback.print_exc()
                warnings.warn(f"failed to check '{rdf_url}': {e}")
            else:
                if not isinstance(report, dict):
                    report_data = report.model_dump(mode="json")
                else:
                    report_data = dict(report)

                del report
                # add tool name and version so it does not have to be extracted from the filename when needed
                report_data["tool"] = tool_name
                report_data["tool_version"] = tool_version

                report_path.parent.mkdir(parents=True, exist_ok=True)
                with report_path.open("wt", encoding="utf-8") as f:
                    json.dump(
                        report_data, f, indent=4, sort_keys=True, ensure_ascii=False
                    )

                processed += 1

            if processed >= 100:
                limit_reached = True
                break

            _total, _used, free = shutil.disk_usage(".")
            if free < 7_000_000_000:
                disk_full = True
                break

        if disk_full:
            print("less than 7GB disk space left, stopping now")
            break

        if limit_reached:
            print("processed items limit reached, stopping now")
            break
