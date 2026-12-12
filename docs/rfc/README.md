# Ouro RFCs

Use an RFC to record a substantial decision about the language, trust
boundary, compatibility, packages, runtime, or repository architecture.
Include the alternatives and migration consequences that reviewers need to
evaluate the decision.

Use the [RFC index](#index) to find a decision. This page also records
[systems design decisions](#systems-design-decisions) and
[RFC 0006 on browser extension libraries](#rfc-0006-browser-extension-libraries).

## Process

1. Copy the [RFC template](0000-template.md) to the next available number.
   The [index](#index) includes RFCs recorded on this page.
2. Describe the problem, proposed behavior, compatibility impact, alternatives,
   tests, and documentation.
3. Open a [pull request](../../CONTRIBUTING.md#opening-a-pull-request)
   for discussion with the RFC marked `proposed`.
4. Mark the RFC `accepted`, `rejected`, `withdrawn`, or `superseded` when a
   decision is made.
5. Link the implementation pull requests and the reference pages for the
   behavior they implement.

Small bug fixes, internal refactors, documentation corrections, and behavior
already fixed by an accepted contract do not need an RFC.

## Index

| RFC | Status | Topic |
| --- | --- | --- |
| [0001](0001-strict-syntax-cleanup.md) | Accepted | Strict project syntax and quality policy |
| [0002](0002-kernel-core-artifact.md) | Superseded | Archived kernel core-artifact schema |
| [0003](0003-ouro-std-http-async-crypto.md) | Accepted | Word, crypto, HTTP-message, and sequential sleep library slice |
| [0004](0004-module-identity.md) | Proposed | Source module identity and import names |
| [0005](0005-performance-execution-contracts.md) | Accepted | Proof relevance, affine buffers, and specialized Win64 execution |
| [0006](#rfc-0006-browser-extension-libraries) | Proposed | Experimental WebAssembly libraries for browser extensions |

Status records the design decision. A proposed RFC may already have an
experimental implementation. An accepted RFC can describe a narrower or
earlier implementation than the current one. Check the [canonical
reference](../README.md), source, and tests for the behavior in this revision.

## Systems design decisions

The [systems foundation](../design.md#proposed-systems-foundation) remains
a proposal. The E1 [memory model](../../tests/compiler/systems/memory_model.ouro)
and [resource model](../../tests/compiler/systems/resource_model.ouro)
use D01–D06 as working assumptions. The remaining rows identify decisions
for specific experiments and open questions. See [systems contract
support](../architecture.md#systems-contract-support) for implemented limits.

| ID | Proposal | E1 status | Decision needed for later work |
| --- | --- | --- | --- |
| D01 | Keep managed values and the collector. Add explicit resources in a separate systems fragment. | E1 assumption | Define how managed and explicitly owned values can cross the fragment boundary. |
| D02 | Start with a separate affine fragment. Reject affine or loan-carrying payloads in unrestricted legacy containers and actions, and such captures in ordinary closures. | E1 assumption | Review the fragment boundary and representation of restricted captures before E3. |
| D03 | Start with lexical loans, explicit initialization, and one-shot actions that consume captured resources. | E1 assumption | Approve the scope, initialization, and consumption rules before E3. |
| D04 | Keep systems operations out of pure conversion and track the dependencies of safety obligations. | E1 assumption | Specify the axioms and primitive assumptions permitted by a strict safety profile. |
| D05 | Check resource usage separately from runtime relevance. | E1 assumption | Define the checks that allow a proof or capability to be erased while preserving rights and behavior. |
| D06 | Retain current raw bit operations and give checked pointers a separate access contract. | E1 assumption | Approve the checked pointer API, any versioned exposed-address contract, and migration for existing raw round trips. |
| D07 | Give target and layout rules one owner. | Approved for the first Windows x86-64 read-only slice | Use one owner for the `U8` and `U32` storage rules. Aggregate and foreign layouts need a separate decision. |
| D08 | Use a small `SystemsCore` layer after logical Core and before MIR for checked resources, places, and invariants. | Approved for read-only slices over retained immutable storage | Agree resource transfer, writable loans, cleanup, and erased proofs before extending the slice. |
| D09 | Use the direct native backend for the first integrated systems slice. | Existing native path | Approve the integration scope and the boundary of any separate LLVM or Cranelift experiments. |
| D10 | Keep the C producer and bootstrap gates through a verified replacement. | Existing migration requirement | Review any replacement against the current migration and generated-artifact contracts. |
| D11 | Choose a library and link mode before E6. | Pending | Choose between a narrow shared-image format and an external linker in a separately approved integration mode. |
| D12 | Keep transfer, thread affinity, and effects explicit at the concurrency boundary. | Approved for the closed Win64 worker in RFC 0005 | A general memory model is required before exposing shared mutation, atomics or general thread APIs. |

An immutable view retains its owner and byte length. A [checked buffer
plan](../architecture.md#checked-buffer-plans) uses one private Win64
allocation and checks moves, lexical loans, initialization, and structured
cleanup before execution. [RFC 0005](0005-performance-execution-contracts.md)
extends this model with structured affine buffer programs, [explicit proof
parameters](../syntax.md#checked-execution-erasure), and closed Win64
workers. General resource values, layouts, and shared memory still need
design decisions. The [native toolchain contract](../design.md#native-toolchain-contract)
and [stage-loop requirements](../build.md#generated-artifacts-and-stage-loop)
apply throughout.

## RFC 0006: Browser extension libraries

- Status: proposed
- Created: 2026-12-03

To try the experiment, [build a library](../tooling.md#browser-library-build)
and [package an extension](../tooling.md#package-a-browser-extension).
For the proposal, review the [design](#proposal), [trust boundary](#trust-and-security),
[baseline evidence](#baseline-and-browser-profiles), [development gate](#development-gate),
[production gate](#production-gate), and [roadmap](#roadmap).

### Summary

This proposal lets browser extensions call Ouro application logic. The first
experiment compiles a checked Ouro library to C and then to WebAssembly
using pinned LLVM tools. A versioned JavaScript boundary
connects the library to WebExtensions and other Web APIs. The selected general
extension profile handles public data and ordinary IndexedDB records. Secret
key handles and encrypted storage require a separate profile. Each extension
owns its application policy.

### Motivation

An extension needs callable library exports that can run in a browser-managed
context. Its background context may stop between events. Messages, network
responses, and stored values can be malformed or stale. The native executable
and IO contracts do not supply the browser entry point, lifecycle, or permission
checks needed for this execution model.

### Proposal

The [builder](../../scripts/browser_wasm_build.py) takes checked Ouro C
output and uses Clang and LLD 21.1.5 for `wasm32-unknown-emscripten`.
It uses the Emscripten 6.0.8-git allocator and Binaryen 132 for Wasm
validation. The [build receipt](../build.md#browser-build-inventory)
identifies inputs and outputs. The [target profiles](../../scripts/browser_wasm_target.py)
use Wasm MVP, 32-bit pointers, 256 KiB of initial linear memory, a 4 MiB
maximum, and a 64 KiB stack. Each module has explicit library exports, a
versioned ABI, and no start function. Extension packaging consumes local
artifacts. Compiler acceptance, engine validation, and extension
installation are separate checks.

The [scalar profiles](../../runtime/browser/abi.mjs) keep linear memory
private. The `wasm32-browser-bytes-v1` profile gives its
[bundled adapter](../../runtime/browser/bytes.mjs) access to module-owned
memory. The application exchanges owned byte snapshots up to 16 KiB through
a single synchronous export. See [browser runtime lifetimes](../tcb.md#browser-runtime-lifetimes)
for the trust boundary.

| Layer | Responsibility |
| --- | --- |
| Ouro compiler and browser build | Check the complete ordered source and imports with the compiler-owned checker. Check requested exports against source types and preserve checked erasure. Reject unsupported target operations and link errors. Produce the module, ABI schema, and build evidence. |
| Runtime and ABI | Check wasm32 layouts and validate arguments and results at the boundary. The `--abi` scalar profile compiles a versioned list of exports over Bool and U64. U64 crosses the boundary as Wasm `i64` and unsigned JavaScript `BigInt`. Scalar modules expose no memory or host imports. Retire a trapped instance. |
| Host adapters | Register extension listeners before asynchronous initialization. Decode bounded versioned messages and authorize the sender using browser metadata. Use explicit capabilities for network, storage, and browser providers. Handle context restart, cancellation, and late completion. |
| Libraries and applications | Put validation, state transitions, and request policy in Ouro where the target supports them. Reuse typed codecs and provider contracts across extensions. Keep application permissions and data policies explicit. |

Chrome and Firefox have separate Manifest V3 profiles. The Chrome profile
uses a background service worker and the Firefox profile uses a background
script. Their test matrix must record the exact browser builds, context start
and restart, local loading under the declared content security policy, and
message handling. A separate support decision can set minimum versions once
there is browser evidence.

### Compatibility and migration

This opt-in library target has its own build command, target profile, runtime,
and extension bundles. The [native toolchain contract](../design.md#native-toolchain-contract)
defines the standard native build and release path. Browser evidence applies
to the browser profile. Retiring a transitional dependency from the native
path and replacing a dependency in the browser path each require their own
acceptance evidence. Changes to the browser ABI require an explicit version
or a documented compatible extension.

### Trust and security

The compiler checker owns declaration acceptance for the entire import closure.
Build metadata and caches identify inputs and results. Emission requires
successful source checking. A new host operation must have a checked
execution contract and explicit authority in the adapter. A foreign result
enters Ouro through validation, with proof obligations checked by the usual
compiler rules. See the [compiler checking boundary](../tcb.md#compiler-checking-boundary).

Browser execution depends on the compiler and seed, C lowering and runtime,
LLVM tools, the Emscripten allocator, the JS loader and adapters, any configured
provider, the browser, and the OS. Artifact verification also depends on the
validator. In the byte profile, the trusted adapter checks the live transfer
windows against the current linear memory and returns owned snapshots. Each
completed synchronous call releases its allocation scope.
Retained Ouro values across suspension require a design
for roots and reclamation. JS task tests use host-owned values. See
[browser runtime lifetimes](../tcb.md#browser-runtime-lifetimes).

Privileged extension contexts enforce permissions for each request. Content
scripts, page data, and network replies are untrusted inputs. Public-byte
snapshots belong to the receiving operation. A future secret resource profile
needs provider-owned handles with instance-scoped lifetimes, a defined cleanup
scope, and evidence from optimized artifacts. Browser shutdown and
provider-internal copies limit what cleanup can guarantee.

### Alternatives

A direct Wasm emitter could give Ouro more control over code generation and
remove the external linker from this profile. It would also require its own
lowering, validator, runtime layout, and differential corpus. The C route
reuses the checked producer for the first experiment. Revisit direct emission
when conformance, measured costs, or a separately approved long-term strategy
justify the change. A native companion can serve workloads that need native
APIs, with a separate installation and messaging trust boundary.

### Validation

The two gates below are proposed acceptance criteria. The observations
apply to the recorded revisions, hosts, and browser versions. Open gaps
include Firefox shutdown failures on Windows, interruption of a pending
Firefox task, and an independent offline rebuild.

#### Baseline and browser profiles

The original comparison used `eluvane/ouro` `main` at
[`a0aca62f876ec20175c611503cacbef297d9d301`](https://github.com/eluvane/ouro/commit/a0aca62f876ec20175c611503cacbef297d9d301)
and local revision `958f5c0976297cf0fabe13a5b792bfb7cd071fa5`.
Each revision needs its own evidence.

##### Compiler and library evidence

| Check | Evidence |
| --- | --- |
| Upstream PR workflow | Run 46965673246 failed. The macOS ARM64 job never acquired a hosted runner after repeated attempts. It had a capacity annotation and no executed steps. The required Kernel aggregate depended on macOS, so that run leaves an acceptance gap. [Workflow run](https://github.com/eluvane/ouro/actions/runs/46965673246) · [macOS check](https://github.com/eluvane/ouro/actions/runs/46965673246/job/143765993887) |
| Local native baseline | A full Windows bootstrap of the local sources passed the ABI checks and produced identical frontend and backend C at P1 and P2. Its compiler built the arithmetic library exercised in Chromium and Firefox. The full Kernel and release profiles remain separate checks. [Validation matrix](../ci.md#validation-matrix) |
| Browser build | The checked Bool fixture passed Binaryen MVP validation and returned the expected value for each input in Node.js. A shared library with two constants and a three-argument function passed its declared ABI checks. A wrong result type prevented publication. [Bool fixture](../../tests/browser/checked_wasm_bool.ouro) · [Library ABI](../../tests/browser/checked_wasm_library_abi.json) |
| U64 build | The checked U64 fixture passed the same build and validation. Node.js round-tripped eight `BigInt` values including `2^53 + 1` and `2^64 - 1`, and rejected out-of-range and wrong-type arguments. The compiler rejected a `Nat -> Nat` export requested with `--signature u64`. [Source fixture](../../tests/browser/checked_wasm_u64.ouro) · [Build tests](../../scripts/browser_wasm_build_test.py) |
| U64 arithmetic | The browser C driver binds 13 checked primitive keys. The public arithmetic module passed 4,608 BigInt comparisons in Node.js. The native Win64 fixture checks shared overflow, carry, borrow and zero-divisor cases. Chromium and Firefox both returned the exact product `18446744065119617025` for `4294967295 × 4294967295`. [Arithmetic fixture](../../tests/browser/checked_wasm_u64_arithmetic.ouro) · [Numeric oracle](../../tests/browser/checked_wasm_u64_arithmetic.mjs) · [Win64 fixture](../../tests/native_managed/source_browser_u64.ouro) |
| Suspended closure experiment | Node.js and the Chromium and Firefox MV3 conformance pages held one checked Ouro closure graph across a timer, exercised cancellation and late delivery, and recovered the live-byte baseline. The diagnostic bridge uses a dedicated allocation scope for that graph. [Timer test](../../tests/browser/checked_wasm_closure.mjs) |
| Packed byte experiment | The diagnostic artifact preserved packed data across `memory.grow(0)` and `memory.grow(1)` in Node.js and both browser conformance pages. Old views detached. Independent snapshots stayed valid. The public byte profile transfers snapshots through bounded windows and presents a `List Nat` to Ouro. [Growth test](../../tests/browser/checked_wasm_packed_bytes.mjs) · [Byte profile](../tooling.md#pass-bytes-between-ouro-and-an-extension) |
| Checked asynchronous extension | Ouro accepts public inputs of 1–64 bytes for SHA-256 and validates the 32-byte result. It refines the context byte into a `BoundedNat` on submission and again when restoring pending state. Both browsers exercised submission and restoration for all 256 wire values. [Checked event handler](../../tests/browser/checked_wasm_async_app.ouro) · [Application checks](../../tests/browser/checked_wasm_async_app.mjs) |
| Portable binary decoding | The checked ULEB128 decoder passed 172 Node.js cases, including one token followed by an intact suffix in a 16 KiB buffer. Chromium 153.0.8010.12 and Firefox 151.0 decoded the canonical U64 maximum and returned the expected suffix in the packaged extension. [Ouro fixture](../../tests/browser/checked_wasm_uleb128.ouro) · [BigInt oracle](../../tests/browser/checked_wasm_uleb128.mjs) |
| Build diagnostics | A generated wrapper failure identifies the requested export and its Ouro signature alongside the checker diagnostic. A uniquely located declaration gets a line and byte column. The optional local debug map links that source span and its C entry to the function index in the built Wasm. [Build command](../tooling.md#browser-library-build) · [Browser build tests](../../scripts/browser_wasm_build_test.py) |

##### Host and browser evidence

| Check | Evidence |
| --- | --- |
| JS host checks | Node.js 24.21.0 passed the ABI, task, transport, public crypto, and extension packaging tests. Its built-in Fetch also decoded a UTF-8 response from a local HTTP server, refused a redirect before reaching the destination, enforced a streaming size limit, and cancelled an open response. [Transport tests](../../runtime/browser/network.test.mjs) · [Packager fixtures](../../tests/browser/webextension.test.mjs) |
| Chrome MV3 service worker | Playwright Chromium `Chrome/153.0.8010.12` loaded the checked Bool, U64, and byte packages. The popup returned the expected Bool, the exact U64 maximum, and independent byte results before and after a worker restart. It rejected an unsupported message version. The checked multiply probe also returned its exact U64 result after each of 100 forced worker stops between completed requests. [Chromium runner](../../tests/browser/run_chromium_extension.py) |
| Firefox MV3 event page | Firefox 155.0 installed the checked byte package. In a temporary test extension the shipped popup page exchanged messages with its event page and passed the byte checks. The Wasm conformance page also passed the closure, memory growth, public SHA-256, and IndexedDB checks. A test background module opened each page in a tab. [Firefox runner](../../tests/browser/run_firefox_extension.py) |
| Browser transport | Chromium 153.0.8010.12 and Firefox 155.0 exercised bounded Fetch, including timeout, malformed data, truncation, redirect refusal, and correct delivery of overlapping requests. The WebSocket channel requires an opener supplied by the host to enforce the handshake policy. Its queue and cancellation tests use test sockets. [Loopback fixture](../../tests/browser/run_loopback_extension.py) · [Transport adapter tests](../../runtime/browser/network.test.mjs) |
| Resource evidence | Both browsers produced local-read, compile, bind, and checked-call measurements. Chromium also reported launch to initial worker discovery, navigation to first checked form result, and sampled resident memory of the browser and its descendants during a byte workload. Diagnostic fixtures exercised closure release and repeated packed-byte calls. Package budgets cover raw Wasm and shipped JavaScript. [Measurement procedure](../ci.md#checked-browser-wasm-build) · [Closure fixture](../../tests/browser/checked_wasm_closure.mjs) · [Packed bytes](../../tests/browser/checked_wasm_packed_bytes.mjs) |

##### Module size and behavior

For the checked digest fixture, restricting the C dispatch table to its public
wrapper reduced the Wasm from 96,559 to 54,713 bytes. The two builds used the
same Ouro source closure, ABI and loader. Their responses matched on 1,792
frames covering all 256 context values. [Fixture](../../tests/browser/checked_wasm_async_app.ouro)

For the ULEB128 library, `--optimize-size` reduced the Wasm from 57,995
to 41,409 bytes and its gzip-9 size from 17,549 to 13,266 bytes. Both
modules passed the same 172 checks. In the optimized module the exported
function index changed from 168 to 176, as recorded in its debug map.
[Build options](../tooling.md#browser-library-build)

##### Application and lifecycle measurements

An application with its own HTML, CSS and JavaScript used the same checked
maximum function in Chromium 153.0.8010.12 and Firefox 151.0. In each
browser the popup submitted five pairs of decimal strings, including the U64
maximum and an out-of-range input. The background checked the sender and
called the one export bound by the application. Both browsers passed all five
submissions with the packaged `bindTextForm` adapter and the cached module
and exited successfully. [Application and build command](../tooling.md#package-a-browser-extension)

In one warm Chromium 153 comparison, reusing the compiled module reduced the
maximum popup's median round trip from 5.6 ms to 0.5 ms and its p95 from
8.2 ms to 1.4 ms. Each variant ran nine warmups and 31 measured calls with
the same Wasm, ABI and inputs. The cached variant ran first in a shared browser
process. [Measurement procedure](../ci.md#checked-browser-wasm-build)

On Windows 11, a fresh Chromium 153 profile with the packaged form adapter
took 313 ms from launch to worker discovery and 218 ms from popup navigation
to the first confirmed result. A fresh Firefox 151 profile took 1,734 ms from
launch to a Marionette session and 281 ms from the start of temporary XPI
installation to the first confirmed result. Each interval has one sample.
The result timings include automated form input. In a separate run of the size-optimized
ULEB128 workload, the highest of 16 browser-tree working-set samples was
515,903,488 bytes. The requested sampling interval was 50 ms. Shared pages
can count in several processes. [Measurement scope](../ci.md#checked-browser-wasm-build)

In a Chromium 153 application package, the optional public WebCrypto and
IndexedDB adapters ran under the default manifest with zero permissions.
The popup passed its input through checked Ouro, hashed `abc` with SHA-256,
and wrote the digest with compare-and-swap. A fresh page context read the
same 32 bytes at revision 1 after reload. [Packaging and task API](../tooling.md#package-a-browser-extension)

A separate U64 probe in Chromium 153.0.8010.12 on Windows 11 took a median
23.8 ms and a nearest-rank p95 of 40.6 ms over 31 stopped-worker requests.
The page and browser process stayed open during the measurement.
[Measurement procedure](../ci.md#checked-browser-wasm-build)

#### Development gate

Development readiness (M-DEV) requires four checked fixtures in both
extension profiles, rejection of invalid imports, exports, and target
metadata, arithmetic and strict codec parity, bounded tasks,
capability-scoped transport, and checked provider results. Retain exact
browser and toolchain versions, revisions, artifact hashes, and results.

The scalar build tests cover source checking, linking, and export validation.
The lifetime and memory-growth fixtures use diagnostic bridges for their
specific ownership contracts.

| Fixture | Required result |
| --- | --- |
| Pure `U64` function | Preserve values above the exact JS `Number` range and reject wrong signatures and invalid host arguments. |
| Closure and inductive value | Preserve behavior across the allowed host boundary without exposing managed object layout. Reject invalid tags and wrong ownership. |
| Suspended computation | Keep a referenced Ouro value live until completion, deliver at most once, and release roots after completion or cancellation. |
| Dense buffer and memory growth | Check live extents and endpoint arithmetic, preserve byte snapshots across growth, and reject stale views. |

##### Source and byte limits

`BoundedNat Domain limit` and `Bytes size` have checked constructors and
rejection fixtures. The browser source collector reaches Win64 dependencies
through the `std/string.ouro` import of `std/runtime.ouro`. Ordinary imports
of `std/bytes.ouro`, `std/jsonrpc.ouro`, and `std/crypto.ouro` exceed its
32-file limit. A direct import of `std/string_prims.ouro` fits the limit.
Ouro accepts a call to `prim_string_length` on a string selected at runtime.
The browser driver has no executable binding for it, and Clang reports
`unsupported browser String primitive ouro.string.length`.
[String fixture](../../tests/browser/unsupported_wasm_string_length.ouro)
Extensions can import the portable `std/byte_validation.ouro` directly.
Its balanced traversal checks the octet range and returns the exact length
or first error offset. The packaged module validated all 16,384 elements
of a mixed buffer in Chromium 153 and of an all-255 buffer in Firefox 151.
The same checked function passed 38 C-host cases including packed and
constructor lists, exact error offsets and the first element over budget.
Its Wasm declares a 4 MiB memory maximum and a 64 KiB stack. The language
interface still uses `List Nat`. A packed traversal without a managed
allocation per element remains open. Extensions can also use the owned-byte
bridge and the public WebCrypto provider. [Octet fixture](../../tests/browser/checked_wasm_byte_validation.ouro) ·
[Checked bytes](../practical_stdlib.md#checked-bytes) ·
[Bounded counts](../practical_stdlib.md#bounded-counts) · [C emission](../../runtime/bootstrap.c)

For a 16 KiB mixed input, stopping octet range checks at zero reduced gross
Ouro allocations from 147,673,576 to 99,966,368 bytes per warm call. For an
all-255 input the counts were 197,804,448 and 185,745,824. On one Windows
host, seven alternating warm calls per build gave median mixed-input times
of 314 and 204 ms and all-255 times of 451 and 357 ms. These timings cover
the Wasm call in Node.js, with the input already copied into the transfer
window. [Heap measurement](../ci.md#checked-browser-wasm-build)

`ByteView n` retains an immutable validated list and the checked extent of
its slice. The slice operation reads the range metadata, and a byte read walks
the owner to the requested position. Chromium 153 read the final byte in a
16 KiB owner before and after restarting the extension worker. Firefox 153
and 155 checked a nested slice and its parent and sibling. Both runs failed
the Windows process-shutdown check. [View fixture](../../tests/browser/checked_wasm_byte_view.mjs) ·
[View API](../practical_stdlib.md#checked-bytes)

The portable `std/hex.ouro` decoder accepts up to 4,096 ASCII hexadecimal
digits per call. Chromium 153 decoded a full mixed-case input before and
after worker restart. Firefox 151 decoded 4,096 lowercase `f` digits into
2,048 bytes of value 255. Node checked the full output of four consecutive
calls against the original 8,192 bytes. The byte ABI still accepts inputs
up to 16 KiB. [Hex fixture](../../tests/browser/checked_wasm_hex.mjs) ·
[Codec contract](../practical_stdlib.md#checked-bytes)

##### Public data and interruption

The public-data fixture ran in Chromium 153.0.8010.12 and Firefox 155.0.
Checked Ouro selects the bytes for a bounded loopback Fetch. The extension
rejects a mismatched echo, hashes the correct reply with WebCrypto, and
commits its digest to IndexedDB. The first page traces both Fetch tasks, the
digest, and the commit. After an actual reload, a new JS context reads the
same digest and revision in one storage task. [Loopback fixture](../../tests/browser/run_loopback_extension.py)

With the smaller dispatch table, Chromium completed the loopback check and
exited successfully. On Windows, Firefox 151.0 and 155.0 made both expected
requests, but the runner could not finish browser shutdown. Those runs returned
exit code 1. This is a separate check from the five form submissions above.

The Chromium worker fixture also stops a worker with a suspended task. The
open sender observes the message channel closing. After restart, the new
worker starts with an empty task trace and handles one new request. The probe
checks for replay through that request's completion. Firefox background
interruption during a pending task still needs its own lifecycle test.
[Browser integration checks](../ci.md#checked-browser-wasm-build)

#### Production gate

Platform production readiness (M-PLATFORM-PROD) requires M-DEV, bounded resource
measurements, reproducible offline unsigned artifacts, dependency integrity and
provenance, passing required checks on the release revision, and an independent
audit of the affected trust boundaries.

##### Locked builds and recovery

The Wasm receipt records SHA-256 for the build recipe inputs, checked
source and C input closure, tool binaries,
and outputs. With `--locked`, the builder requires a trusted version 2
`Ouro.lock` and verifies each imported package tree. A native-installed package
built successfully in this mode and the builder rejected a modified binary
asset in the vendor tree. Repeated and relocated locked builds on the same
Windows host produced identical artifacts and receipts. A Windows rollback
test restored both previous package directories and the original lock after
replacement of `Ouro.lock` failed. A fresh copy of a completed installation
with two binary packages passed `verify --sha256`. Verification rejected
a changed asset in a separate copy and refused the project with a publication
marker. Automatic recovery after abrupt termination and an offline rebuild
on an independent host remain open. [Package verification](../pkg.md#lockfile-and-verification) ·
[Build inventory](../build.md#browser-build-inventory)

##### Supply chain inventory

The CycloneDX 1.6 inventory was checked against the unsigned maximum,
public digest and locked-package extensions. They contained 12, 13 and 13
files respectively. Their checked Ouro source closures contained four,
five and three files. Each inventory also identified 117 C sources and
headers by hash. The locked example included the dependency version and
its notice hash. [Packaging command](../tooling.md#package-a-browser-extension)

##### Secret resources

For a profile that offers secret resources or encrypted storage, acceptance
includes cleanup of known copies, authenticated transactional updates, and
recovery under interruption and concurrent writers. Supported claims must
state the measured scope of the
browser, lifecycle, side-channel, and recovery guarantees. Applications remain
responsible for validating their own use of the platform.

### Roadmap

The development gate covers the baseline and backend decision (W00), target and
checked boundary (W01), dense bytes and numeric behavior (W02), runtime (W03),
build (W04), ABI (W05), tasks (W06), extension packaging and messages (W07),
strict codecs (W08), transport (W09), providers (W10), and the real-browser
harness (W11). Production adds supply chain integrity (W14), validated
application data (W15), resource measurements (W16), and adversarial
verification and independent review (W17). The general extension profile uses
ordinary persistence. A profile that accepts secrets would also require the
deferred secret-resource and encrypted-record contracts (W12–W13).
Application-specific network profiles (W18) require a separate decision.

| Conditional work | When to consider it |
| --- | --- |
| W19. Direct Wasm emission | After the checked runtime and ABI have a browser conformance baseline, and measurements or compiler strategy justify a second route. Require differential results before replacing the C route. |
| W20. Optimization | After W16 identifies a bottleneck. Retain differential behavior and validate affected artifacts against the resource budgets. |
| W21. Async syntax and effects | After the task model and browser integration work. Require a separate language decision and verify that ownership and capability checks survive desugaring. |
| W22. Isolated workers and additional providers | After task, extension, and resource boundaries are established. Review transfer, late completion, and context lifetime separately. |
| W23. Shared memory or additional Wasm profiles | After W17. Require a separate proposal for each profile, with a memory and feature model and conformance evidence. |

Each new execution profile repeats the acceptance checks for the trust
boundaries it changes.

### Documentation

The command reference owns the [browser build](../tooling.md#browser-library-build)
and [extension packaging](../tooling.md#package-a-browser-extension) commands.
[Browser runtime lifetimes](../tcb.md#browser-runtime-lifetimes) describes
the runtime boundary and current byte and resource behavior. The
[CI reference](../ci.md#checked-browser-wasm-build) covers local browser
checks and measurement procedures.
