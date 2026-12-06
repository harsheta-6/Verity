import asyncio
import json
from contextlib import AsyncExitStack
from uuid import UUID

from app.actions.adversary import AdversarialVerifier
from app.actions.drafter import ActionDrafter
from app.actions.models import ActionRequest
from app.actions.policy import TARGETS
from app.actions.service import ActionService
from app.actions.store import ActionStore
from app.config import Settings
from app.models import ActionKind
from app.providers import ChatCompletionProvider

COMMANDS = (
    "draft-action",
    "show-action",
    "list-actions",
    "approve-action",
    "reject-action",
    "simulate-action",
)


def add_commands(commands):
    draft = commands.add_parser(
        "draft-action", help="Draft and gate an action in the local simulated outbox"
    )
    draft.add_argument("run_id", type=UUID)
    draft.add_argument("--kind", choices=[kind.value for kind in ActionKind], required=True)
    draft.add_argument("--target", choices=sorted(TARGETS), required=True)
    draft.add_argument("--claim", type=UUID, action="append", required=True, dest="claim_ids")
    draft.add_argument("--cadence", choices=("once", "daily", "weekly"))
    draft.add_argument("--supersedes", type=UUID)
    draft.add_argument("--fixture", action="store_true", help="Use scripted action providers")
    show = commands.add_parser(
        "show-action", help="Load an action, gate, approval and event history"
    )
    show.add_argument("action_id", type=UUID)
    listing = commands.add_parser("list-actions", help="Inspect the simulated outbox")
    listing.add_argument("--run", type=UUID, dest="run_id")
    for name in ("approve-action", "reject-action", "simulate-action"):
        command = commands.add_parser(name, help="Record an explicit local outbox transition")
        command.add_argument("action_id", type=UUID)
        command.add_argument("--version", type=int, required=True)
        command.add_argument("--actor", required=True)
        command.add_argument("--reason", required=True)


async def propose(args, settings, store):
    request = ActionRequest(
        kind=args.kind,
        target=args.target,
        evidence_claim_ids=args.claim_ids,
        cadence=args.cadence,
        supersedes_action_id=args.supersedes,
    )
    async with AsyncExitStack() as stack:
        drafter, adversary = None, None
        if args.fixture:
            from bench.action_cases import action_provider

            provider = await stack.enter_async_context(action_provider(settings, "drafter"))
            auditor = await stack.enter_async_context(action_provider(settings, "adversary"))
            drafter, adversary = ActionDrafter(provider), AdversarialVerifier(auditor)
        elif settings.model_api_key is not None:
            provider = await stack.enter_async_context(ChatCompletionProvider(settings))
            drafter = ActionDrafter(provider)
            if settings.action_adversary_model_name:
                config = Settings(
                    **(settings.model_dump() | {"model_name": settings.action_adversary_model_name})
                )
                auditor = await stack.enter_async_context(ChatCompletionProvider(config))
                adversary = AdversarialVerifier(auditor)
        return await ActionService(
            store, drafter, adversary=adversary, mode="fixture" if args.fixture else "live"
        ).propose(args.run_id, request)


def run_command(args, settings, ledger):
    store = ActionStore(ledger)
    if args.command == "draft-action":
        record = asyncio.run(propose(args, settings, store))
    elif args.command == "show-action":
        record = store.get(args.action_id)
        if record is None:
            print(json.dumps({"error": "action_not_found"}))
            return 1
    elif args.command == "list-actions":
        print(
            json.dumps(
                [record.model_dump(mode="json") for record in store.list(run_id=args.run_id)],
                indent=2,
            )
        )
        return 0
    else:
        operation = {
            "approve-action": "approve",
            "reject-action": "reject",
            "simulate-action": "simulate",
        }[args.command]
        record = store.transition(
            args.action_id,
            operation,
            expected_version=args.version,
            actor=args.actor,
            reason=args.reason,
        )
    print(record.model_dump_json(indent=2))
    return 1 if args.command == "draft-action" and record.action.gate_result == "blocked" else 0
