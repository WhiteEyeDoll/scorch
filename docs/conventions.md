# Coding conventions

[Documentation index](README.md) · [Agent guidance](../AGENTS.md) · [Architecture](design/architecture.md) · [Test suite](testing.md)

Concrete rules for writing Scorch code, for people and coding agents alike. [AGENTS.md](../AGENTS.md) sets the safety contracts and architecture boundaries; this document says how code inside those boundaries is shaped.

**These rules beat local precedent.** Code that breaks a rule here is refactor debt, not an example to follow. Do not copy a pattern because a neighbouring module uses it; when you touch such code, bring it in line or leave it alone, but do not extend it. If a rule does not fit a real case, change the rule in this document in the same change and say why.

## Choosing a type

Use exactly one of these kinds for each job:

| What the value is                                                                                                       | Kind                                                                    |
| ----------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| Any record of fields, internal or not: provider records, plans, outcomes, files on disk, JSON documents, registered metadata, requests, time bounds, resolved selections, bundles of callbacks | pydantic `BaseModel`, subclassing one of the shared bases (see below)  |
| An object that holds a live resource or a protocol-typed collaborator (a provider, a provider context, a lock)          | an ordinary class                                                       |
| A behaviour a provider may implement                                                                                    | `typing.Protocol`, one small protocol per capability                    |
| A closed set of string values                                                                                           | `type Name = Literal[...]`, defined once in the module that owns it, or a set that adds to another's as `Literal[...] \| Other`; its members are read only through `Choice` (`scorch/values.py`); there are no enums |
| A primitive with rules (an ID, a timestamp, a reference)                                                                | an `Annotated[...]` alias, defined once and reused everywhere           |

The test between the first two rows is mechanical: if pydantic can build the model without `arbitrary_types_allowed` or `SkipValidation`, it is a `BaseModel`. `Callable` fields and generic models declared with PEP 695 syntax, such as a `Step` generic over `Item`, need neither. Never use those escape hatches. A field pydantic cannot validate means the class holds a resource and is not a record.

Do not use dataclasses, pydantic dataclasses, `NamedTuple`, `TypedDict`, ad-hoc tuples as records, or dicts with fixed keys passed between functions. A function that returns more than one value whose meaning is not obvious from the call site returns a model.

Parse external payloads (SDK responses, YAML, JSON, pasted input) once, at the edge that receives them, into a model or an alias. Code further in receives typed values, never the raw `dict`. A model of a third-party payload, such as a Slack response, declares only the fields Scorch reads and ignores the rest (the shared `Payload` base in `models.py`, with `extra="ignore"`, beside the general `Record`; each provider subclasses it, as Slack's `SlackPayload` does), because the platform adds fields without notice. That is parsing at the edge, not mirroring the SDK's schema.

## Pydantic

- **Config comes from a shared base.** Do not write a `ConfigDict` on an individual model. Every model sets `hide_input_in_errors=True`, so a validation error never echoes private input, and `extra="forbid"`, except third-party payload models (see above). Models are `strict=True` unless they parse a file or payload whose types need coercion. A single lax field carries `Field(strict=False)` and a comment saying why.
- **Validation lives on types.** Before writing a validator, use `Field` constraints, pydantic types (`AwareDatetime`, `StrictStr`), or an existing alias (`OpaqueId`, `UtcTimestamp`, `Day`, `ChannelReference`, `ProviderName`, `WorkspaceAlias`, `DisplayText`). A rule that applies to more than one field becomes an `Annotated` alias with an `AfterValidator`. Use `field_validator` only for a rule that is genuinely specific to one field of one model. Use `model_validator(mode="after")` only for invariants across fields. Validators never do I/O or have side effects.
- **One way in.** Call `model_validate` only on untrusted or unstructured input. Trusted code constructs models with keyword arguments. Never build a dict in code just to validate it, and never `model_dump` a model to rebuild the same model. `model_copy(update=...)` skips validation, so use it only with values that are already validated. The one deliberate exception is safety revalidation: the engine rebuilds what a caller hands it through its model, the limits and the request a discovery receives and, before the first change, the whole plan `apply()` receives, because a caller may have bypassed validation, and it rebuilds every answer a provider gives it as exactly the shared record ([cleanup execution](design/cleanup-execution.md)). All of them go through one helper, `revalidated()` in `cleanup/_validation.py`; a request reaches it through `checked_request()` beside it, which first refuses a value outside the subject's closed sets through `Choice`, because a rebuild alone takes a `str` subclass equal to every member for one, and the engine then uses only the rebuilt request. Never remove that as a simplification; it may only move to an equivalent mechanism such as `revalidate_instances="always"`, with a test showing a bypassed plan is still refused.
- **Immutable by default.** Models are `frozen=True`. A mutable model subclasses `MutableRecord` (`scorch/models.py`), which sets `validate_assignment=True`, and says in its docstring why it must change after construction. Never mutate a frozen model, including through `object.__setattr__`.
- **No metaprogramming around pydantic.** No `__pydantic_init_subclass__` checks, no fields declared only under `TYPE_CHECKING`, no dynamically created models. If inheritance fights field order or validation, compose a field instead of subclassing.
- **One model per concept.** A second model with the same fields as another, such as a report entry that mirrors a domain model, needs a docstring stating what it deliberately differs in (for example, which private fields it leaves out). Conversion between the two lives in exactly one function. If nothing differs, reuse the model.
- **Keep values typed.** Store `datetime`, `date`, and numbers in models, and let serialization (`model_dump(mode="json")`) or the renderer format them. Do not store pre-formatted strings.

## Collections and primitives

- Immutable data holds `tuple[X, ...]` for ordered values, `frozenset[X]` for sets, and `ReadOnlyMap[K, V]` (`scorch/models.py`) for a map, with `StringMap` for a string map such as a provider's credentials: it is copied when validated and read-only afterwards. Mutable working values use `list`, `set`, and `dict`. A frozen model does not hold a `list` or `dict`.
- Parameters accept the abstract type the function needs (`Sequence`, `Iterable`, `Mapping`); return values are concrete.
- Deduplicating while keeping order is the job of the shared `unique()` helper in `scorch/values.py` (as an `AfterValidator` on a field), and refusing two entries with one key the job of `unique_by()` beside it, not a per-model validator.
- Use the named aliases in signatures too: an ID parameter is `OpaqueId`, not `str`.
- Datetimes are always timezone-aware and normalized to UTC. Never create a naive datetime or call `datetime.now()` without `UTC`. Date limits are UTC instants, the start included and the end excluded; the CLI's dates and times both exclude what they name.
- `None` means absent or unknown. Do not use `""`, `0`, or `-1` as sentinels.
- A value a provider hands back, such as a change's outcome, or a refusal's `outcome` and `fallback`, is read through `Choice` and fails safe when it is not an exact member: an unknown outcome is uncertain, and an unknown fallback is none.
- Options that exclude each other are one field, not several booleans, such as `MessageAction` (`"delete"`, `"redact"`, `"delete_or_redact"`, or `"redact_or_delete"`) and `ProviderError.fallback` (`"redact"`, `"delete"`, or `None`). Boolean parameters are keyword-only.

## Component responsibilities

Each component does its own job and only that. The [architecture](design/architecture.md#modules) says which component owns what, and its "Does not own" column binds as much as "Owns". [Provider neutrality](#provider-neutrality) applies these rules to providers.

- **The engine** (`cleanup/`) owns the cleanup policy: scope, eligibility, revalidation, outcomes, fallbacks, and cancellation. It decides; it never prompts, prints, reads configuration, or knows a platform.
- **The shared provider contracts** (`providers/` outside any provider's package) define what a provider offers and the records that cross the boundary. They hold neither policy nor platform knowledge.
- **A provider** owns its platform: syntax, transport, pagination, verifying answers, classifying refusals, and its limitations and their wording. It reports facts, such as outcomes, codes, meanings, and limitations, and never decides policy or presentation.
- **The application layer** (`application/`) owns what every front end shares: the configuration, credential, and pin files, choosing and changing a workspace, signing in, token renewal, identity binding, pinning, and a cleanup run's steps from the saved workspace to its outcomes. It prompts and prints nothing: what only a front end can do, such as asking a person for a value, an approval, or a confirmation, or showing progress and waiting for the configuration directory, reaches it through a callback, and it returns plain records. Its refusals name their codes; it imports no front end, nor Typer, Click, or Rich.
- **The CLI** is a front end: options, prompts and the typed confirmation, the event loop, rendering, reports, and error codes with their exit statuses. It reaches the engine, the application layer, and providers only through their public interfaces and never repeats one of their rules; it opens no provider and runs no engine cleanup but through the application layer.
- **One rule, one owner.** A rule is implemented and worded in exactly one component. Another component that needs it calls the owner or receives its result; it does not copy the check or the text. A deliberate second check, such as a run calling `check_changes()` before discovery while `apply()` checks again, is allowed only when the owner's check stays authoritative and a comment says so.
- **Facts cross, not instructions.** A component hands the next one typed records, such as a plan, an outcome, a `meaning`, or a `Limitation`, not pre-formatted output or flags that steer the receiver's own policy.
- **Extend the owner, do not reach around it.** When a change needs another component's knowledge, add to the owner's interface, such as a field, a protocol method, or an event. Importing another component's private module or copying its knowledge is a defect.
- **The test.** Each component's tests show its responsibility without the others' internals: engine tests use fake providers, provider tests mock the SDK or a local server, application tests drive its flows through fake callbacks, and CLI tests use fake providers through the registry. A test that needs another component's internals to pass points to a leak.

## Provider neutrality

Scorch cleans up any chat service a provider supports. Slack is one provider, not the product. Only a provider's own code and documents are specific to it.

- **Code.** Provider-specific code lives in the provider's package (`providers/<name>/`), its tests (`tests/providers/<name>/`), and its live-suite target. Shared code, which is the engine, the application layer, the shared provider contracts and models, the registry, and the CLI, never branches on a provider, never states a provider's syntax, codes, scopes, or limits, and never assumes there is only one provider. The one exception is the registry's list of built-in providers.
- **Text.** Messages and help from shared code say "the service" or "the provider", never a provider's name. A provider's own text, such as its error messages and selector help, states facts about its platform only: never a CLI option or command, and never a rule every provider shares, which shared code states once.
- **Documents.** A provider's documents live under `docs/providers/<name>/`: its sign-in, channel syntax, limits and observed behaviour, error codes and their fixes, walk-throughs, and design notes. General documents describe Scorch for every provider and name a provider only as a labelled example, such as "Slack's `set:archived`". To send a reader to what each provider documents, such as its sign-in or channel guide, they link the [providers index](providers/README.md), never one provider's pages, which would leave out every provider added later; a link to one provider's page belongs only to a labelled example, such as "[Slack's verification](providers/slack/design.md#verifying-search-hits) shows how one provider bounds the reads". The README's supported services and the providers index are the only lists of providers.
- **Examples.** A comment, docstring, or document may name a provider only to illustrate a general statement, and labels it as that provider's.
- **The test.** Adding a provider adds its package, its tests, and its document directory, and lists it where [adding a provider](design/adding-a-provider.md#how-one-is-added) says providers are listed: `_BUILTINS`, [the providers index](providers/README.md), and the README's supported services. If it would need any other general document or shared module changed, that document or module was not neutral.

## Messages, files, and reactions

The three cleanup subjects go through the same layers: engine, CLI command, report, renderer, and provider adapter.

- Write the shared flow once and parameterize it with what differs per subject (a small spec object or table), instead of three functions that differ in names.
- A behaviour change in one subject is checked against the other two in the same change. Either make the same change or state why the subject differs. Unintended divergence between siblings is a defect.
- Tests for behaviour shared by the subjects are parametrized across them.

## Duplication

- Before writing a helper, search for an existing one: time bounds (`providers/models.py`), safe error codes (`errors.py`), YAML reading into a model, the per-workspace file layout (`WorkspaceFile`), and private writes (`application/config.py`), error reporting (`cli/`), channel references (`providers/models.py` and `providers/values.py`), readable text and closed sets (`scorch/values.py`), and fields serialized only when set (`OMIT_NONE` and `OMIT_FALSY` in `scorch/models.py`).
- Do not copy a block of four lines or more, in tests as in the code they test. Near-duplicates with renamed identifiers count as copies too, though the duplicate check cannot see them; extract the shared part or parameterize it. A test that needs a value another test or the code already states, such as an expected request or report header, takes it from the shared builder in `tests/support/` or asserts the contract (keys, flags, counts) rather than restating the prose.
- Each user-facing message and error code is defined once.

## Functions and modules

- Split a function when it grows past a cyclomatic complexity of 10 or 50 statements, along its responsibilities, before adding to it. Command functions follow *parse options → resolve the selection → act → render*.
- Functions take at most five parameters, and at most three positionally; the rest are keyword-only. A Typer command declares one parameter per option, so it is exempt from the count (`# noqa: PLR0913` with that reason), but takes every option after `ctx` keyword-only. It hands its options to the shared flow as one record, such as `CleanupOptions`. The cleanup subcommands build theirs with one builder, `cleanup_options(ctx, ...)`, which reads the options they all declare alike from what Click parsed, so each subcommand has the same short shape instead of near-copies of one block. Those parameters are then declarations the command's body never names; that is the one exception to the rule against unused parameters below, and it holds only for options a shared builder reads.
- No wrappers that only forward or rename, no re-exports under another name, no unused parameters, and no code kept "for later". A function that names a precondition, raises when it fails, and returns nothing is not a forwarding wrapper, even when its body is one call: the name says why the caller checks, such as `check_store` refusing an unusable credential store before any prompt.
- Module-level mutable state is only for process-wide resources, such as a lock registry, and says why in a comment.

## Errors

- Raise a `ChatError` subclass whose message is safe for users. Error codes are short `snake_case` strings passed through `safe_code`.
- Never put a third-party exception's text, a raw SDK response, or a credential into a message. Use `raise ... from None` when the cause may carry private data.
- Catch `Exception` or `BaseException` only at a sanitization, cancellation, uncertain-outcome, observer, or output boundary, with a comment naming which. An observer boundary is where a caller's own callback raised inside provider code: its exception is carried past the provider's error translation unchanged (`ObserverFailure` in `providers/events.py`), neither sanitized nor counted as a failed request. An output boundary is where showing recorded outcomes failed, such as printing a report or closing a progress display: the outcomes outlive the failure to show them, which is reported beside them instead of replacing them.
- Give an exception class to each way a caller handles errors, and carry the exact variant as a code: the CLI raises `CliError(message, code=...)`, and a family that callers handle alike, such as `ConfigError`, is a subclass that supplies its code as a default, which a more specific refusal overrides. Add a class only when a caller catches it specifically; for a public error, a library user's code counts as a caller.

## Comments, docstrings, and names

- Comments explain intent, constraints, and tradeoffs, never what the next line does. Do not narrate history ("used to", "no longer", "older versions") unless the comment explains code that still handles that case.
- Claims about verified external behaviour name their basis (a test, an SDK version, a documented API), not the date of a check.
- Use the [glossary](glossary.md) terms. One concept has one name across code, CLI output, and docs.
- Update the affected documents in the same change.

## Documents

- A shell code block holds one action, such as one command, so a reader who copies the block runs exactly that. Commands that are alternatives, or steps run one after another, each get a block of their own.
- Prose before each block, or the heading of a step it is the whole of, says what it does. A shell block holds no comments.

## Tests

Follow the [test-suite guide](testing.md). In addition:

- Shared fakes live in `tests/support/` and are typed against the protocols they replace.
- Assert behaviour and contracts, not private attributes, internal call order, or long prose strings.
- Parametrize near-identical tests instead of copying them.
- A new test must fail without the change it guards. Before adding one for an apparent gap, show the gap is real by breaking the code it would guard.

## Enforcement

The tools check what they can:

- Ruff bans dataclasses, pydantic dataclasses, `SkipValidation`, `NamedTuple`, `TypedDict`, `namedtuple`, and `enum` (`TID251`), and limits complexity (`C901`), statements (`PLR0915`), arguments (`PLR0913`), and positional arguments (`PLR0917`) to the values above. The tests follow the same limits, with two exemptions in `pyproject.toml`: test modules are exempt from both argument limits, because pytest passes fixtures as arguments, and `tests/support/` modules from the total count only, because a builder takes one keyword per field it sets; builders still take at most three positional arguments.
- pylint runs one check, `duplicate-code`, over every Python file: four identical lines in two places fail, after ignoring imports, signatures, docstrings, and comments (`[tool.pylint]` in `pyproject.toml`). It compares lines as written, so it misses copies with renamed identifiers. pylint honours a disable only for a whole module, so no Python file may carry a `pylint:` pragma.
- [`tests/test_conventions.py`](../tests/test_conventions.py) checks what ruff cannot see: no `arbitrary_types_allowed`, `object.__setattr__`, or `__pydantic_init_subclass__`; `ConfigDict(` only in the shared bases; every shared base frozen and hiding input from validation errors; every model Scorch defines, found by importing every module of the package, the scripts, and the live suite's library, subclassing a shared base, hiding input, and either frozen or validating assignment with a docstring; no `noqa` on a size limit except the Typer command exemption; no `pylint:` pragma; and no `get_args` outside `Choice`, in the tests as in the code.
- The architecture tests (`tests/test_architecture.py`, `tests/cleanup/test_architecture.py`, `tests/cli/test_architecture.py`, `tests/cli/test_click_imports.py`, and the boundary checks in `tests/test_harness.py`) read every import from the source with one scanner (`tests/support/imports.py`), an import inside a function included, and refuse, in the package, an import by a computed name or of a function that makes one: no library package, which is every package and top-level module but a front end (listed once, in `FRONT_ENDS`) and `scorch/__main__.py`, which only launches the CLI, imports a front end; the application layer imports no Typer, Click, or Rich; a front end opens no provider and runs no engine cleanup but through the application layer, checked by module, so neither a module nor a package that holds one may be imported whole, and by object, so neither may a name an application module imports from one; the engine imports no Rich, Typer, application, or provider code; providers never import the application layer, Rich, or Typer; only a provider's own package and the registry import a provider's modules or SDK, so no provider imports another's, and the engine, application, and CLI tests and the shared test support reach providers only through the registry; no module imports the public `click` package, and only `scorch.cli._click` imports Typer's own or reaches it by attribute; and test modules never import each other.
- [`tests/providers/test_provider_text.py`](../tests/providers/test_provider_text.py) holds every built-in provider's own text to [provider neutrality](#provider-neutrality): nothing it registers, declares, or reports names a CLI option or command.
- Reviewers check the rest by hand.
