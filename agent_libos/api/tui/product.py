"""Host product layer for the terminal workbench.

A product (for example a course-specific assistant) customizes branding, the
per-turn authority contract, extra slash commands and turn bookkeeping without
forking the workbench.  Everything here is Host composition: products receive
the local Runtime object and never become a model-facing surface.  Authority
still comes only from the Task Authority Manifest a product returns, which the
runtime primitives enforce.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from agent_libos import Runtime


@dataclass(frozen=True)
class ProductCommand:
    """A slash command owned by the product.

    ``name`` includes the leading slash.  Commands appear in completion, the
    command palette, F1 help and, when ``leader_key`` is set, the ctrl+x leader.
    """

    name: str
    english: str
    chinese: str
    leader_key: str | None = None
    suggested: bool = False
    takes_argument: bool = False


class ProductUI(Protocol):
    """The narrow UI facade the workbench app hands to product commands.

    Every method must be called on the UI thread.  ``run_background`` runs a
    blocking callable in a worker and delivers its result (or shows its error)
    back on the UI thread.
    """

    chinese: bool

    def t(self, english: str, chinese: str) -> str: ...

    def pick_choice(
        self,
        title: str,
        choices: list[tuple[str, str]],
        callback: Callable[[str | None], Any],
        *,
        detail: str = "",
        current: str | None = None,
    ) -> None: ...

    def show_text(self, title: str, text: str) -> None: ...

    def notify_text(self, text: str, *, error: bool = False) -> None: ...

    def run_background(
        self,
        fn: Callable[[], Any],
        done: Callable[[Any], Any] | None = None,
    ) -> None: ...

    def request_exit(self, code: str) -> None: ...

    def set_composer_text(self, text: str) -> None: ...

    def refresh_product(self) -> None: ...


@dataclass(frozen=True)
class TurnResources:
    """Resource names a product needs to compile a per-turn manifest."""

    human: str
    workspace: str
    git: str
    shell_policy: dict[str, Any]
    directory: Callable[[str], str]

    def grant(self, resource: str, *rights: str, **extra: Any) -> dict[str, Any]:
        return {"resource": resource, "rights": list(rights), "delegable": False, **extra}


@dataclass(frozen=True)
class TurnFinished:
    """Host-observed facts about one sealed workbench turn."""

    session_id: str
    turn_id: str
    status: str
    profile_id: str
    model: str | None
    user_text: str
    outputs: list[str]
    started_at: str | None
    finished_at: str | None
    usage: dict[str, Any] = field(default_factory=dict)
    patch_paths: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TurnInput:
    """One piece of user input the workbench delivered to a turn's model.

    ``kind`` is ``"message"`` for a message the user sent, ``"answer"`` for an
    answer to the model's question and ``"decline"`` when the user declined
    to answer it; ``prompt`` is then the model's question as the user saw it.
    """

    session_id: str
    turn_id: str
    kind: str
    text: str
    submitted_at: str
    prompt: str | None = None


class WorkbenchProduct:
    """Default product: the stock Agent libOS coding workbench.

    Subclasses override only what they need.  Hooks must be cheap and must not
    raise for ordinary conditions; the workbench reports unexpected errors.
    """

    name: str = "Agent libOS"
    language: str | None = None
    commands: tuple[ProductCommand, ...] = ()
    # Whether the per-user Agent libOS LLM profile store is merged into the
    # configuration.  Products that manage their own model settings turn this
    # off so profiles from other tools never appear in their model menu.
    host_llm_profiles: bool = True

    # -- presentation -----------------------------------------------------
    def home_title(self) -> list[str] | None:
        """Lines that replace the home wordmark, or None for the default."""
        return None

    def home_text(self, chinese: bool) -> str | None:
        """Extra text shown on the home screen below the wordmark."""
        return None

    def trust_detail(self, chinese: bool) -> str | None:
        """Replacement for the trust dialog's description of granted access."""
        return None

    def status_text(self, chinese: bool) -> str | None:
        """Short product status for the status bar (for example the current lab)."""
        return None

    def missing_model_hint(self, chinese: bool) -> str | None:
        """Shown instead of sending when the selected model lacks credentials."""
        return None

    # -- runtime composition ----------------------------------------------
    def on_runtime_open(self, runtime: Runtime) -> None:
        """Register Host images, tools or Skills before the workbench starts."""

    def turn_manifest(self, resources: TurnResources) -> dict[str, Any] | None:
        """Return ``authorized_capabilities`` / ``approval_policy`` for a turn.

        Returning None keeps the stock coding contract.  ``issued_by`` and the
        workbench metadata are always set by the workbench itself.
        """
        return None

    def trusted(self, runtime: Runtime) -> None:
        """Called after the user trusts the project (prepare product folders)."""

    def turn_context(self) -> str | None:
        """Host context appended to each message delivered to the model."""
        return None

    def owns_image(self, image_id: str) -> bool:
        """Whether ``image_id`` is an earlier version of this product's coding image.

        Turns on such an image stay readable after an upgrade.  The workbench
        never continues them: it closes a parked or unfinished one, and the
        next message starts a new conversation on the current image.
        """
        return False

    def on_turn_input(self, record: TurnInput) -> None:
        """Bookkeeping when user input reaches a turn, before the turn finishes.

        Called once per delivered message or answer, so a product can keep a
        durable record even when the turn later ends without its input.
        """

    def on_turn_finished(self, record: TurnFinished) -> None:
        """Bookkeeping after a turn is sealed (for example a usage log)."""

    # -- commands ------------------------------------------------------------
    def run_command(self, ui: ProductUI, name: str, argument: str) -> None:
        """Handle one of ``commands``."""


DEFAULT_PRODUCT = WorkbenchProduct()
