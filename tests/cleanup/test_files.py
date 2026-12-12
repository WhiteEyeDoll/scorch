"""File-only rules: the scope rule, orphan mode, and files listed several times.

What files share with messages and reactions is tested once per subject, with
``@subjects``, in modules such as test_subjects.py, test_progress.py,
test_provider_contract.py, and test_retention.py.
"""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from scorch.cleanup import FileCleanup, FilePlan, FileRequest, FileScope, TimeBounds
from scorch.errors import ChatError
from scorch.providers.models import Channel, File, FileShare, Limitation
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME, OTHER, RANDOM, file, share_message
from tests.support.providers import (
    Call,
    FileProvider,
    Listing,
    ShareRemovingFileProvider,
    file_deletion,
    share_removal,
)


def provider_of(files: Iterable[File] = ()) -> FileProvider:
    return FileProvider(identity=ME, channels=(GENERAL, RANDOM, OTHER), files=files)


async def test_only_files_shared_entirely_inside_the_scope_are_eligible():
    provider = provider_of(
        [
            file("F1", "C1"),
            file("F2", "C1", "C2"),
            file("F3", "C1", "C3"),  # also in an unselected channel
            file("F4", "C1", "C2"),  # C2 excluded below
            file("F5", "C1", owner="someone"),
            file("F6", "C1", deletable=False),
            file("F7"),  # orphan: never part of a channel run
        ]
    )
    plan = await FileCleanup(provider).discover(["C1", "C2"], exclude=["C2"])
    assert [f.id for f in plan.files] == ["F1"]
    assert [c.id for c in plan.channels] == ["C1"]
    # F2, F3, and F4 each touch a channel outside the scope.
    assert plan.shared_elsewhere == 3
    assert plan.ineligible == 1
    assert plan.files_scope == "channels"
    assert provider.listings == [
        Listing(operation="list_files", channel_ids=("C1",), files_scope="channels")
    ]


async def test_scope_is_judged_before_deletability_as_for_messages():
    # An undeletable file outside the scope is counted for the scope, not as
    # ineligible, so the counts mean the same for files and messages.
    provider = provider_of(
        [file("F1", "C1", "C3", deletable=False), file("F2", deletable=False)]
    )
    plan = await FileCleanup(provider).discover(["C1"])
    assert (plan.shared_elsewhere, plan.ineligible) == (1, 0)
    provider = provider_of(
        [file("F1", "C1", deletable=False), file("F2", deletable=False)]
    )
    plan = await FileCleanup(provider).discover(
        request=FileRequest(files_scope="orphaned")
    )
    assert plan.files == ()
    assert plan.ineligible == 1


async def test_orphan_mode_takes_no_channels_and_keeps_only_shareless_files():
    provider = provider_of([file("F1", "C1"), file("F2"), file("F3", owner="x")])
    cleanup = FileCleanup(provider)
    plan = await cleanup.discover(request=FileRequest(files_scope="orphaned"))
    assert [f.id for f in plan.files] == ["F2"]
    assert plan.channels == ()
    assert plan.files_scope == "orphaned"
    assert provider.listings == [
        Listing(operation="list_files", channel_ids=(), files_scope="orphaned")
    ]
    with pytest.raises(ChatError, match="no channel scope"):
        await cleanup.discover(["C1"], request=FileRequest(files_scope="orphaned"))


@pytest.mark.parametrize("include", ["C1", [None], {"C1": True}])
async def test_orphan_mode_checks_its_inclusions_before_refusing_them(include):
    # Inclusions are checked as for every discovery, so an argument that is
    # not even a list of references is refused as one.
    provider = provider_of([file("F1")])
    with pytest.raises(ChatError, match="Channel inclusions must be a sequence"):
        await FileCleanup(provider).discover(
            include, request=FileRequest(files_scope="orphaned")
        )
    assert provider.log == []


async def test_channels_and_orphaned_files_are_planned_together():
    provider = provider_of(
        [file("F1", "C1"), file("F2"), file("F3", "C1", "C3"), file("F4", "C3")]
    )
    plan = await FileCleanup(provider).discover(
        ["C1"], request=FileRequest(files_scope="channels_and_orphaned")
    )
    # In scope or shared nowhere: planned. Also shared outside the scope:
    # skipped, because deleting would remove it there too. Elsewhere only:
    # not counted.
    assert [file.id for file in plan.files] == ["F1", "F2"]
    assert plan.shared_elsewhere == 1
    assert plan.files_scope == "channels_and_orphaned"
    # One list_files call serves both parts, so a provider can use one listing.
    assert [
        (listing.operation, listing.channel_ids, listing.files_scope)
        for listing in provider.listings
    ] == [
        ("list_files", (), "channels_and_orphaned"),
        ("list_files", ("C1",), "channels_and_orphaned"),
    ]


def test_a_file_plan_has_channels_unless_it_covers_orphaned_files_only():
    with pytest.raises(
        ValueError, match="channels unless it covers orphaned files only"
    ):
        FilePlan(
            provider=FAKE,
            identity=ME,
            channels=(),
            files_scope="channels",
            files=(),
        )
    with pytest.raises(
        ValueError, match="channels unless it covers orphaned files only"
    ):
        FilePlan(
            provider=FAKE,
            identity=ME,
            channels=(GENERAL,),
            files_scope="orphaned",
            files=(),
        )


async def test_orphan_plans_reject_files_that_regained_a_share_and_vice_versa():
    provider = provider_of([file("F1")])
    plan = await FileCleanup(provider).discover(
        request=FileRequest(files_scope="orphaned")
    )
    shared = plan.model_copy(update={"files": (file("F1", "C1"),)})
    with pytest.raises(ChatError, match="contains ineligible"):
        await FileCleanup(provider).apply(shared)
    scoped = await FileCleanup(provider_of([file("F2", "C1")])).discover(["C1"])
    orphan_in_scope = scoped.model_copy(update={"files": (file("F2"),)})
    with pytest.raises(ChatError, match="contains ineligible"):
        await FileCleanup(provider).apply(orphan_in_scope)
    assert provider.changes == []


def versioned(
    listings: dict[str, list[File]], base: Callable[[], FileProvider] = provider_of
) -> FileProvider:
    """A different snapshot of the same file through each channel's listing,
    from a provider ``base`` makes."""
    provider = base()
    provider.file_versions = listings
    return provider


def either_order(
    first: File, second: File, *, base: Callable[[], FileProvider] = provider_of
) -> list[FileProvider]:
    """``first`` through C1 and ``second`` through C2, then the other way round."""
    return [
        versioned({"C1": [first], "C2": [second]}, base),
        versioned({"C1": [second], "C2": [first]}, base),
    ]


async def test_identical_versions_of_a_file_are_planned_once():
    provider = provider_of([file("F1", "C1", "C2"), file("F2", "C2")])
    plan = await FileCleanup(provider).discover(["C1", "C2"])
    assert [f.id for f in plan.files] == ["F1", "F2"]
    assert (plan.ineligible, plan.shared_elsewhere) == (0, 0)


@pytest.mark.parametrize(
    "second",
    [{"deletable": False}, {"day": 11}, {"owner": "someone"}],
    ids=["not-deletable", "other-time", "other-owner"],
)
async def test_disagreeing_versions_of_a_file_never_favour_deletion(second):
    # Versions are judged together, in either order: one that disagrees makes
    # the file ineligible, counted once and never planned.
    for provider in either_order(
        file("F1", "C1", "C2"), file("F1", "C1", "C2", **second)
    ):
        plan = await FileCleanup(provider).discover(["C1", "C2"])
        assert plan.files == ()
        assert plan.ineligible == 1
        assert plan.shared_elsewhere == 0


async def test_shares_seen_in_any_version_count_for_the_scope_rule():
    for provider in either_order(file("F1", "C1", "C2"), file("F1", "C1", "C2", "C3")):
        plan = await FileCleanup(provider).discover(["C1", "C2"])
        assert plan.files == ()
        assert plan.shared_elsewhere == 1
        assert plan.ineligible == 0


@pytest.mark.parametrize(
    ("first", "second", "kept"), [(1, 3, 3), (None, 2, 2), (None, None, None)]
)
async def test_hidden_shares_never_skip_a_file_and_the_largest_count_is_kept(
    first, second, kept
):
    # Shares the service does not place are not judged by scope: the file
    # stays the user's to delete, with the most any listing counted.
    for provider in either_order(
        file("F1", "C1", "C2", hidden_shares=first),
        file("F1", "C1", "C2", hidden_shares=second),
    ):
        plan = await FileCleanup(provider).discover(["C1", "C2"])
        assert [(f.id, f.hidden_shares) for f in plan.files] == [("F1", kept)]
        assert (plan.shared_elsewhere, plan.ineligible) == (0, 0)


async def test_a_share_in_an_unsent_message_seen_in_any_version_counts():
    for provider in either_order(
        file("F1", "C1", "C2"), file("F1", "C1", "C2", unsent_shares=1)
    ):
        plan = await FileCleanup(provider).discover(["C1", "C2"])
        assert plan.files == ()
        assert plan.shared_elsewhere == 1


async def test_skipped_files_are_counted_once_however_often_they_are_listed():
    provider = provider_of(
        [file("F1", "C1", "C2", "C3"), file("F2", "C1", "C2", deletable=False)]
    )
    plan = await FileCleanup(provider).discover(["C1", "C2"])
    assert plan.files == ()
    assert plan.shared_elsewhere == 1
    assert plan.ineligible == 1
    assert [listing.channel_ids for listing in provider.listings] == [("C1",), ("C2",)]


async def test_skips_are_counted_only_inside_the_dates():
    provider = provider_of(
        [
            file("F1", "C1", deletable=False, day=10),
            file("F2", "C1", deletable=False, day=20),
            file("F3", "C1", "C3", day=10),
            file("F4", "C1", "C3", day=20),
        ]
    )
    plan = await FileCleanup(provider).discover(
        ["C1"], bounds=TimeBounds(end=datetime(2024, 1, 15, tzinfo=UTC))
    )
    assert (plan.ineligible, plan.shared_elsewhere) == (1, 1)


# Ownership and the date bounds are rechecked for every subject in
# test_subjects.py; these are the rules only files have.
@pytest.mark.parametrize(
    "tampered",
    [
        pytest.param(
            {"files": (file("F1", "C1", deletable=False),)}, id="not-deletable"
        ),
        pytest.param({"files": (file("F1", "C1", "C3"),)}, id="shared-outside"),
    ],
)
async def test_apply_rechecks_every_planned_file_before_any_deletion(tampered):
    provider = provider_of([file("F1", "C1")])
    plan = await FileCleanup(provider).discover(
        ["C1"], bounds=TimeBounds(end=datetime(2024, 1, 15, tzinfo=UTC))
    )
    assert [item.id for item in plan.files] == ["F1"]
    with pytest.raises(ChatError, match="contains ineligible"):
        await FileCleanup(provider).apply(plan.model_copy(update=tampered))
    assert provider.changes == []


def removing(files: Iterable[File] = ()) -> ShareRemovingFileProvider:
    return ShareRemovingFileProvider(
        identity=ME, channels=(GENERAL, RANDOM, OTHER), files=files
    )


async def test_a_share_the_provider_cannot_take_out_is_kept_not_planned():
    # As a link preview in C1 holds F2: the provider found it cannot edit it.
    stuck = file("F2", "C1", "C3", held=True)
    stuck = stuck.model_copy(
        update={
            "share_messages": tuple(
                message.model_copy(update={"removable": message.channel_id != "C1"})
                for message in stuck.share_messages
            )
        }
    )
    provider = removing([stuck, file("F3", "C1", "C3", held=True)])
    plan = await FileCleanup(provider).discover(["C1", "C2"])
    assert [(s.file.id, s.message.channel_id) for s in plan.shares] == [("F3", "C1")]
    assert plan.kept_in_channels == 1


async def test_a_file_also_shared_elsewhere_is_taken_out_of_the_selection():
    provider = removing(
        [
            file("F1", "C1", held=True),
            file("F2", "C1", "C2", "C3", held=True),
            file("F3", "C1", "C3", held=True, others=("C1",)),
            file("F4", "C1", "C3"),  # its share messages are not known
        ]
    )
    plan = await FileCleanup(provider).discover(["C1", "C2"])
    # Wholly inside the selection: deleted. Also elsewhere: each of the
    # user's shares in the selection is taken out, and the file stays.
    assert [f.id for f in plan.files] == ["F1"]
    assert [(s.file.id, s.message.channel_id) for s in plan.shares] == [
        ("F2", "C1"),
        ("F2", "C2"),
    ]
    # F3 stays in C1 through someone else's message; F4 cannot be taken out.
    assert (plan.kept_in_channels, plan.shared_elsewhere) == (1, 1)
    result = await FileCleanup(provider).apply(plan)
    assert (result.deleted, result.removed) == (1, 2)
    assert provider.changes == [
        file_deletion("F1"),
        share_removal("F2", "C1-1"),
        share_removal("F2", "C2-1"),
    ]


@pytest.mark.parametrize(
    ("exclude", "deleted", "taken_out"),
    [([], ["F1", "F2"], []), (["C3"], ["F1"], ["F2"])],
    ids=["unprotected", "excluded-channel"],
)
async def test_reaching_everywhere_deletes_whole_files_except_from_excluded_channels(
    exclude, deleted, taken_out
):
    provider = removing(
        [file("F1", "C1", "C2", held=True), file("F2", "C1", "C3", held=True)]
    )
    plan = await FileCleanup(provider).discover(
        ["C1"], exclude=exclude, request=FileRequest(file_reach="everywhere")
    )
    assert [f.id for f in plan.files] == deleted
    assert [s.file.id for s in plan.shares] == taken_out
    assert plan.protected == tuple(exclude)
    # Exclusions are resolved only when there are some.
    assert (Call(operation="resolve_exclusions") in provider.log) is bool(exclude)


class _MisshapenResolver(FileProvider):
    """Has a ``resolve_exclusions`` Scorch cannot call."""

    def resolve_exclusions(self) -> list[Channel]:
        raise AssertionError


@pytest.mark.parametrize("provider_class", [FileProvider, _MisshapenResolver])
async def test_reaching_everywhere_needs_a_provider_that_resolves_exclusions(
    provider_class,
):
    provider = provider_class(
        identity=ME, channels=(GENERAL, RANDOM, OTHER), files=[file("F1", "C1", "C3")]
    )
    with pytest.raises(ChatError, match="cannot resolve exclusions"):
        await FileCleanup(provider).discover(
            ["C1"], exclude=["C3"], request=FileRequest(file_reach="everywhere")
        )
    # Refused before any request, as every missing read is.
    assert provider.log == []


@pytest.mark.parametrize("reach", ["selected", "everywhere"])
async def test_a_file_shared_only_outside_the_selection_is_outside_whatever_the_reach(
    reach,
):
    outside = file("F2", "C3", held=True)
    provider = removing([file("F1", "C1", held=True), outside])
    plan = await FileCleanup(provider).discover(
        ["C1"], request=FileRequest(file_reach=reach)
    )
    # A plan handed to apply() with it is refused before any change.
    with pytest.raises(ChatError, match="contains ineligible"):
        await FileCleanup(provider).apply(
            plan.model_copy(update={"files": (*plan.files, outside)})
        )
    # Nor does a provider that returns it plan or count it: the engine owns
    # the final scope.
    provider.overshare = True
    overshared = await FileCleanup(provider).discover(
        ["C1"], request=FileRequest(file_reach=reach)
    )
    assert (overshared.files, overshared.shares, overshared.shared_elsewhere) == (
        plan.files,
        (),
        0,
    )
    assert provider.changes == []


async def test_a_provider_that_cannot_take_files_out_skips_them():
    provider = provider_of([file("F1", "C1", "C3", held=True)])
    plan = await FileCleanup(provider).discover(["C1"])
    assert (plan.files, plan.shares, plan.shared_elsewhere) == ((), (), 1)


@pytest.mark.parametrize(
    "share",
    [
        # The file is wholly inside the selection: it is deleted, not taken out.
        FileShare(file=file("F1", "C1", held=True), message=share_message("C1")),
        # Someone else's message.
        FileShare(
            file=file("F1", "C1", "C3", held=True, others=("C1",)),
            message=share_message("C1", "someone"),
        ),
        # A channel outside the selection.
        FileShare(file=file("F1", "C1", "C3", held=True), message=share_message("C3")),
    ],
    ids=["whole-file", "someone-elses", "outside"],
)
async def test_apply_refuses_a_share_discovery_would_not_take_out(share):
    provider = removing([share.file])
    plan = (await FileCleanup(provider).discover(["C1"])).model_copy(
        update={"files": (), "shares": (share,)}
    )
    with pytest.raises(ChatError, match="ineligible"):
        await FileCleanup(provider).apply(plan)
    assert provider.changes == []


async def test_share_messages_count_only_when_every_listing_names_them():
    listed, unnamed = file("F1", "C1", "C3", held=True), file("F1", "C1", "C3")
    for first, second in ((listed, unnamed), (unnamed, listed)):
        provider = removing()
        provider.file_versions = {"C1": [first], "C2": [second]}
        plan = await FileCleanup(provider).discover(["C1", "C2"])
        assert (plan.shares, plan.shared_elsewhere) == ((), 1)


@pytest.mark.parametrize(
    ("described", "kept_in_channels", "shared_elsewhere"),
    [
        # One listing found the provider cannot take the file out with it.
        ({"removable": False}, 1, 0),
        # The listings disagree on who wrote it.
        ({"author_id": "someone"}, 0, 1),
    ],
    ids=["not-removable", "other-author"],
)
async def test_versions_of_one_share_message_that_disagree_never_take_the_file_out(
    described, kept_in_channels, shared_elsewhere
):
    listed = file("F1", "C1", "C3", held=True)
    other = listed.model_copy(
        update={
            "share_messages": tuple(
                message.model_copy(update={"removable": True})
                if message.channel_id != "C1"
                else message.model_copy(update=described)
                for message in listed.share_messages
            )
        }
    )
    for first, second in ((listed, other), (other, listed)):
        provider = removing()
        provider.file_versions = {"C1": [first], "C2": [second]}
        plan = await FileCleanup(provider).discover(["C1", "C2"])
        assert plan.shares == ()
        assert (plan.kept_in_channels, plan.shared_elsewhere) == (
            kept_in_channels,
            shared_elsewhere,
        )


_TAKE_OUT_GAP = Limitation(
    code="take_out_gap",
    message="Taking a file out leaves something behind",
    subjects=frozenset({"files"}),
    condition="taken_out",
)


@pytest.mark.parametrize("shared_beyond", [False, True])
async def test_a_take_out_limitation_is_stated_only_on_a_plan_that_takes_out(
    shared_beyond,
):
    channels = ("C1", "C3") if shared_beyond else ("C1",)
    provider = removing([file("F1", *channels, held=True)])
    provider.limitations = (_TAKE_OUT_GAP,)
    plan = await FileCleanup(provider).discover(["C1"])
    assert bool(plan.shares) is shared_beyond
    assert plan.limitations == ((_TAKE_OUT_GAP,) if shared_beyond else ())
    # A plan that drops it, once it takes something out, is refused.
    if shared_beyond:
        with pytest.raises(ChatError, match="does not state"):
            await FileCleanup(provider).apply(
                plan.model_copy(update={"limitations": ()})
            )
        assert provider.changes == []


@pytest.mark.parametrize("condition", ["taken_out", "orphaned"])
def test_only_a_file_limitation_can_depend_on_a_file_condition(condition):
    with pytest.raises(ValidationError):
        Limitation(
            code="take_out_gap",
            message="Taking a file out leaves something behind",
            subjects=frozenset({"files", "messages"}),
            condition=condition,
        )


_ORPHAN_GAP = Limitation(
    code="orphan_gap",
    message="Some files listed as orphaned are not",
    subjects=frozenset({"files"}),
    condition="orphaned",
)


@pytest.mark.parametrize(
    ("files_scope", "stated"),
    [("channels", False), ("orphaned", True), ("channels_and_orphaned", True)],
)
async def test_an_orphan_limitation_is_stated_only_on_a_plan_of_orphaned_files(
    files_scope: FileScope, stated
):
    provider = provider_of([file("F1", "C1")])
    provider.limitations = (_ORPHAN_GAP,)
    include = [] if files_scope == "orphaned" else ["C1"]
    plan = await FileCleanup(provider).discover(
        include, request=FileRequest(files_scope=files_scope)
    )
    assert plan.limitations == ((_ORPHAN_GAP,) if stated else ())


async def test_a_file_in_an_unsent_message_is_never_orphaned():
    # A provider that lists it as orphaned anyway does not get it planned.
    provider = provider_of([file("F1"), file("F2", unsent_shares=1)])
    plan = await FileCleanup(provider).discover(
        request=FileRequest(files_scope="orphaned")
    )
    assert [f.id for f in plan.files] == ["F1"]
    assert (plan.ineligible, plan.shared_elsewhere) == (0, 0)


@pytest.mark.parametrize(
    ("reach", "deleted", "taken_out"),
    [("selected", [], ["F1"]), ("everywhere", ["F1"], [])],
)
async def test_a_file_in_an_unsent_message_is_shared_beyond_the_selection(
    reach, deleted, taken_out
):
    # Scorch cannot take a file out of a message not sent yet: it is only
    # taken out of the selected channels, unless the plan reaches everywhere.
    provider = removing([file("F1", "C1", held=True, unsent_shares=1)])
    plan = await FileCleanup(provider).discover(
        ["C1"], request=FileRequest(file_reach=reach)
    )
    assert [f.id for f in plan.files] == deleted
    assert [s.file.id for s in plan.shares] == taken_out


@pytest.mark.parametrize(
    ("unsent_to", "deleted", "taken_out"),
    [((), ["F1"], []), (("C2",), ["F1"], []), (("C2", "C3"), [], ["F1"])],
    ids=["not-known", "unprotected", "excluded-channel"],
)
async def test_reaching_everywhere_keeps_a_file_unsent_to_an_excluded_channel(
    unsent_to, deleted, taken_out
):
    # As a share there would: the file is only taken out of the selected
    # channels.
    provider = removing(
        [file("F1", "C1", held=True, unsent_shares=2, unsent_to=unsent_to)]
    )
    plan = await FileCleanup(provider).discover(
        ["C1"], exclude=["C3"], request=FileRequest(file_reach="everywhere")
    )
    assert [f.id for f in plan.files] == deleted
    assert [s.file.id for s in plan.shares] == taken_out
    await FileCleanup(provider).apply(plan)
    assert provider.changes == [
        *(file_deletion(f) for f in deleted),
        *(share_removal(f, "C1-1") for f in taken_out),
    ]


async def test_every_destination_any_version_names_for_an_unsent_share_counts():
    for provider in either_order(
        file("F1", "C1", "C2", held=True, unsent_shares=1, unsent_to=("C2",)),
        file("F1", "C1", "C2", held=True, unsent_shares=1, unsent_to=("C3",)),
        base=removing,
    ):
        plan = await FileCleanup(provider).discover(
            ["C1", "C2"], exclude=["C3"], request=FileRequest(file_reach="everywhere")
        )
        # One version takes it to the excluded C3: it is kept, and taken out.
        assert plan.files == ()
        [kept] = {share.file for share in plan.shares}
        assert (kept.unsent_shares, set(kept.unsent_channel_ids)) == (2, {"C2", "C3"})


async def test_exclusions_are_resolved_only_after_the_provider_passes_its_checks():
    provider = removing([file("F1", "C1", "C3", held=True)])
    # A declaration the engine cannot read refuses the provider first.
    provider.limitations = "not a tuple"  # ty: ignore[invalid-assignment]
    with pytest.raises(ChatError):
        await FileCleanup(provider).discover(
            ["C1"], exclude=["C3"], request=FileRequest(file_reach="everywhere")
        )
    assert Call(operation="resolve_exclusions") not in provider.log
