"""Read the verified extension assets used by the browser runners."""

from hashlib import sha256
from itertools import islice
import json
from os import scandir
from pathlib import Path
from typing import NamedTuple


ROOT = Path(__file__).resolve().parents[2]
POPUP = "webextension/probe.html"
CONFORMANCE = "conformance.html"
BACKGROUND = "webextension/background.mjs"
LIBRARY_ARTIFACTS = ("module.wasm", "abi.json", "abi.mjs")
PROBE_ASSETS = (POPUP, BACKGROUND, "webextension/popup.mjs", "webextension/probe.mjs", "webextension/protocol.mjs")
PACKAGE_ASSETS = {
    *LIBRARY_ARTIFACTS, *PROBE_ASSETS, "manifest.json", "probe.json",
}
SHIPPED_JS_ASSETS = tuple(sorted(name for name in PACKAGE_ASSETS if Path(name).suffix in {".js", ".mjs", ".cjs"}))
WASM_BUDGET_BYTES = 2 * 1024 * 1024
JS_GLUE_BUDGET_BYTES = 256 * 1024
COMPILER_RECEIPT_MAX_BYTES = 1024 * 1024
SMALL_ASSET_MAX_BYTES = 64 * 1024
SCALAR_PROBE_MAX_BYTES = 8 * 1024
BYTE_PROBE_MAX_BYTES = 256 * 1024
PROBE_BACKGROUNDS = {
    "chrome": {"service_worker": BACKGROUND, "type": "module"},
    "firefox": {"scripts": [BACKGROUND], "type": "module"},
}
PROBE_CSP = "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; object-src 'none'"
OWNED_BYTES_PROFILE = "wasm32-browser-bytes-v1"
CONFORMANCE_SOURCES = {
    **{name: name for name in (
        "runtime/browser/abi.mjs", "runtime/browser/crypto-provider.mjs",
        "runtime/browser/storage.mjs", "runtime/browser/tasks.mjs",
        "tests/browser/checked_wasm_async_app.mjs", "tests/browser/checked_wasm_closure.mjs",
        "tests/browser/checked_wasm_packed_bytes.mjs", "tests/browser/extension_host_conformance.mjs",
        "tests/browser/wasm_conformance.mjs", "tests/browser/wasm_conformance_assert.mjs",
    )},
    CONFORMANCE: "tests/browser/wasm_conformance.html",
}
CONFORMANCE_ASSETS = (
    "manifest.json", BACKGROUND, *CONFORMANCE_SOURCES,
    "retained-closure.wasm", "packed-bytes.wasm", "packed-diagnostic.wasm", "memory-export.txt",
    "async-app/manifest.json", *(f"async-app/{name}" for name in LIBRARY_ARTIFACTS),
)
MAXIMUM_SAMPLE = "samples/examples/browser_maximum"
MAXIMUM_APP_SOURCES = {
    "webextension/dom.mjs": "runtime/browser/dom.mjs",
    **{name: f"{MAXIMUM_SAMPLE}/app/{name}" for name in ("background.mjs", "popup.html", "popup.mjs", "popup.css")},
    **{name: f"runtime/browser/{name}" for name in ("abi.mjs", "webextension/probe.mjs", "webextension/protocol.mjs")},
}
MAXIMUM_APP_ASSETS = {*MAXIMUM_APP_SOURCES, *LIBRARY_ARTIFACTS, "manifest.json"}
MAXIMUM_SOURCE_UNITS = (f"{MAXIMUM_SAMPLE}/maximum.ouro", "std/types.ouro", "runtime/word_u64.ouro", "runtime/word_u64_ops.ouro")
MAXIMUM_PROFILE = "wasm32-browser-scalar-v1"
APP_POPUP = "popup.html"
APP_BACKGROUND = "background.mjs"


class VerifiedPackage(NamedTuple):
    assets: dict[str, bytes]
    build: dict
    compiler_receipt: dict


def _read_bounded_file(path, name, limit, *, size_budget=False):
    if not path.is_file():
        raise ValueError(f"{name}: expected a regular package asset")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        rule = "remaining raw bytes in the size budget" if size_budget else "raw bytes in the input limit"
        raise ValueError(f"{name}: exceeds {limit} {rule}")
    return data


def read_asset(package, name, *, limit=None, budget=None):
    asset = (package / name).resolve(strict=True)
    if not asset.is_relative_to(package):
        raise ValueError(f"package path escapes the directory: {name}")
    if limit is None:
        limit = SMALL_ASSET_MAX_BYTES
    if budget is not None and budget <= limit:
        return _read_bounded_file(asset, name, budget, size_budget=True)
    return _read_bounded_file(asset, name, limit)


def _verify_shipped_inventory(package, asset_names=PACKAGE_ASSETS):
    files = {package / name for name in asset_names | {"build.json"}}
    directories = {path.parent for path in files}
    known = files | directories
    for directory in sorted(directories):
        if directory.resolve(strict=True) != directory:
            raise ValueError(f"package inventory: linked directory {directory.relative_to(package)}")
        with scandir(directory) as entries:
            candidates = (Path(entry.path) for entry in islice(entries, len(known) + 1))
            extra = min((entry for entry in candidates if entry not in known), default=None)
        if extra is not None:
            raise ValueError(f"package inventory: unrecorded shipped asset {extra.relative_to(package)}")


def _read_json_object(data, name):
    def unique_fields(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError(f"{name}: duplicate field {key}")
            fields[key] = value
        return fields

    value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ValueError(f"{name}: expected a JSON object")
    return value


def _verify_probe_manifest(data, profile):
    expected = {
        "manifest_version": 3,
        "name": "Ouro browser probe",
        "version": "0.1.0",
        "background": PROBE_BACKGROUNDS[profile],
        "action": {"default_popup": POPUP},
        "content_security_policy": {"extension_pages": PROBE_CSP},
    }
    manifest = _read_json_object(data, "manifest.json")
    if type(manifest.get("manifest_version")) is not int or manifest != expected:
        raise ValueError(f"manifest.json: expected the repository {profile} probe manifest")


def _probe_loader(abi, receipt, record):
    schema = _read_json_object(abi, "abi.json")
    target = receipt.get("target", {})
    if not isinstance(target, dict):
        raise ValueError("compiler receipt: expected a target record")
    if "maxBytes" in schema:
        if (record.get("libraryProfile") != OWNED_BYTES_PROFILE or target.get("profile") != OWNED_BYTES_PROFILE
                or type(target.get("abi_version")) is not int or target["abi_version"] != 1
                or type(schema.get("abiVersion")) is not int or schema["abiVersion"] != 1):
            raise ValueError("expected the owned-bytes package and compiler receipt with ABI version 1")
        limit = schema["maxBytes"]
        if type(limit) is not int or type(target.get("max_buffer_bytes")) is not int or limit != target["max_buffer_bytes"]:
            raise ValueError("owned-bytes limit differs from the compiler receipt")
        return "bytes.mjs"
    if "libraryProfile" in record or target.get("profile") == OWNED_BYTES_PROFILE:
        raise ValueError("the owned-bytes profile requires an owned-bytes ABI")
    return "abi.mjs"


def _verify_package_record(package, compiler_receipt, profile, asset_names):
    build = read_asset(package, "build.json")
    record = _read_json_object(build, "build.json")
    if profile not in PROBE_BACKGROUNDS or record["profile"] != profile:
        raise ValueError(f"expected the {profile} extension package")
    receipt_bytes = _read_bounded_file(compiler_receipt, "compiler receipt", COMPILER_RECEIPT_MAX_BYTES)
    if record["compilerReceiptSha256"] != sha256(receipt_bytes).hexdigest():
        raise ValueError("the compiler receipt hash differs from the package record")
    receipt = _read_json_object(receipt_bytes, "compiler receipt")
    if receipt["kind"] != "ouro.browser-library.v1":
        raise ValueError("expected an ouro.browser-library.v1 compiler receipt")
    hashes = record["sha256"]
    if not isinstance(hashes, dict) or hashes.keys() != asset_names:
        raise ValueError("the package record does not cover the expected extension assets")
    return build, record, receipt, hashes


def _read_recorded_asset(package, hashes, name, **limits):
    asset = read_asset(package, name, **limits)
    if sha256(asset).hexdigest() != hashes[name]:
        raise ValueError(f"{name} hash differs from the package record")
    return asset


def verified_package(package, compiler_receipt, *, profile, enforce_size_budget=False):
    build, record, receipt, hashes = _verify_package_record(package, compiler_receipt, profile, PACKAGE_ASSETS)
    if enforce_size_budget:
        _verify_shipped_inventory(package)

    assets = {"abi.json": _read_recorded_asset(package, hashes, "abi.json")}
    loader = _probe_loader(assets["abi.json"], receipt, record)
    probe_limit = BYTE_PROBE_MAX_BYTES if loader == "bytes.mjs" else SCALAR_PROBE_MAX_BYTES
    input_limits = {"module.wasm": WASM_BUDGET_BYTES, "probe.json": probe_limit}
    remaining_js = JS_GLUE_BUDGET_BYTES
    for name in sorted(PACKAGE_ASSETS - {"abi.json"}):
        budget = None
        if enforce_size_budget:
            if name == "module.wasm":
                budget = WASM_BUDGET_BYTES
            elif name in SHIPPED_JS_ASSETS:
                budget = remaining_js
        assets[name] = _read_recorded_asset(package, hashes, name, limit=input_limits.get(name), budget=budget)
        if name in SHIPPED_JS_ASSETS:
            remaining_js -= len(assets[name])
    _verify_probe_manifest(assets["manifest.json"], profile)
    for name in LIBRARY_ARTIFACTS:
        if name == "abi.mjs" and name not in receipt["artifacts"]:
            if loader == "abi.mjs":
                continue
            raise ValueError("the owned-bytes compiler receipt must record the abi.mjs hash")
        if receipt["artifacts"][name]["sha256"] != hashes[name]:
            raise ValueError(f"{name} hash differs from the compiler receipt")
    runtime = ROOT / "runtime/browser"
    for name in PROBE_ASSETS:
        if assets[name] != read_asset(runtime, name):
            raise ValueError(f"{name} differs from the repository probe asset")
    if assets["abi.mjs"] != read_asset(runtime, loader):
        raise ValueError("abi.mjs differs from the repository loader")
    return VerifiedPackage({**assets, "build.json": build}, record, receipt)


def packaged_assets(package, compiler_receipt, *, profile, enforce_size_budget=False):
    return verified_package(package, compiler_receipt, profile=profile, enforce_size_budget=enforce_size_budget).assets


def maximum_app_assets(package, compiler_receipt, *, profile):
    build, record, receipt, hashes = _verify_package_record(package, compiler_receipt, profile, MAXIMUM_APP_ASSETS)
    if record.get("kind") != "ouro.browser-extension-app.v1" or record.get("libraryProfile") != MAXIMUM_PROFILE:
        raise ValueError("expected the packaged unsigned integer maximum app")
    target = receipt["target"]
    if target["profile"] != MAXIMUM_PROFILE or type(target["abi_version"]) is not int or target["abi_version"] != 1:
        raise ValueError("expected the scalar maximum app compiler receipt with ABI version 1")
    source_units = {name: sha256(read_asset(ROOT, name)).hexdigest() for name in MAXIMUM_SOURCE_UNITS}
    main = f"{MAXIMUM_SAMPLE}/maximum.ouro"
    if receipt["source"] != {"path": main, "sha256": source_units[main]} or receipt["sourceUnits"] != source_units:
        raise ValueError("compiler receipt: source hashes differ from the maximum app sources")

    _verify_shipped_inventory(package, MAXIMUM_APP_ASSETS)
    assets = {
        name: _read_recorded_asset(package, hashes, name, limit=WASM_BUDGET_BYTES if name == "module.wasm" else None)
        for name in sorted(MAXIMUM_APP_ASSETS)
    }
    for name in LIBRARY_ARTIFACTS:
        if receipt["artifacts"][name]["sha256"] != hashes[name]:
            raise ValueError(f"{name} hash differs from the compiler receipt")
    for name, source in MAXIMUM_APP_SOURCES.items():
        if assets[name] != read_asset(ROOT, source):
            raise ValueError(f"{name} differs from the repository maximum app asset")
    schema = _read_json_object(assets["abi.json"], "abi.json")
    expected_schema = _read_json_object(read_asset(ROOT, f"{MAXIMUM_SAMPLE}/exports.json"), "sample exports")
    if type(schema.get("abiVersion")) is not int or schema != expected_schema:
        raise ValueError("abi.json: expected the maximum app ABI")

    app = _read_json_object(read_asset(ROOT, f"{MAXIMUM_SAMPLE}/app/app.json"), "sample app")
    background = {"service_worker": APP_BACKGROUND} if profile == "chrome" else {"scripts": [APP_BACKGROUND]}
    expected_manifest = {
        "manifest_version": 3,
        "name": app["name"],
        "version": app["version"],
        "background": {**background, "type": "module"},
        "action": {"default_popup": APP_POPUP},
        "content_security_policy": {"extension_pages": f"{PROBE_CSP}; style-src 'self'; img-src 'self'"},
    }
    manifest = _read_json_object(assets["manifest.json"], "manifest.json")
    if type(manifest.get("manifest_version")) is not int or manifest != expected_manifest:
        raise ValueError(f"manifest.json: expected the repository {profile} maximum app manifest")
    return {**assets, "build.json": build}


def conformance_assets(package):
    limits = {name: WASM_BUDGET_BYTES for name in CONFORMANCE_ASSETS if name.endswith(".wasm")}
    limits["async-app/manifest.json"] = COMPILER_RECEIPT_MAX_BYTES
    assets = {name: read_asset(package, name, limit=limits.get(name)) for name in CONFORMANCE_ASSETS}
    expected_manifest = {
        "manifest_version": 3,
        "name": "Ouro Wasm conformance",
        "version": "1.0.0",
        "background": {"service_worker": BACKGROUND, "type": "module"},
        "content_security_policy": {
            "extension_pages": "script-src 'self' 'wasm-unsafe-eval'; object-src 'self'; connect-src 'self';",
        },
    }
    if json.loads(assets["manifest.json"]) != expected_manifest:
        raise ValueError("expected the local Wasm conformance manifest")
    for name, source in CONFORMANCE_SOURCES.items():
        if assets[name] != read_asset(ROOT, source):
            raise ValueError(f"{name} differs from the repository fixture")
    receipt = json.loads(assets["async-app/manifest.json"])
    app_source = "tests/browser/checked_wasm_async_app.ouro"
    if (receipt["kind"] != "ouro.browser-library.v1"
            or receipt["target"]["profile"] != "wasm32-browser-bytes-v1"
            or receipt["source"]["path"] != app_source
            or receipt["source"]["sha256"] != sha256(read_asset(ROOT, app_source)).hexdigest()):
        raise ValueError("expected a compiler receipt for the checked digest application")
    for name in LIBRARY_ARTIFACTS:
        if sha256(assets[f"async-app/{name}"]).hexdigest() != receipt["artifacts"][name]["sha256"]:
            raise ValueError(f"async-app/{name} differs from the compiler receipt")
    if assets["async-app/abi.mjs"] != read_asset(ROOT, "runtime/browser/bytes.mjs"):
        raise ValueError("the digest application requires the repository byte loader")
    if assets[BACKGROUND] != b"chrome.runtime.onInstalled.addListener(() => {});\n":
        raise ValueError("expected the conformance service worker")
    return assets
