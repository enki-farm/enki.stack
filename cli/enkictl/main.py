from __future__ import annotations

import functools
import sys
from pathlib import Path

import questionary
import typer
from pydantic import ValidationError

from enkictl.checks import preflight as check_prerequisites
from enkictl.components import REGISTRY, defaults, phases, resolve
from enkictl.components.apps import REGISTRY as OPTIONAL_COMPONENTS
from enkictl.components.librechat import CHART_VERSION
from enkictl.config import (
    REFERENCE,
    Configuration,
    Profile,
    Secrets,
    StackError,
    dump,
    private_write,
    read_yaml,
    stack_root,
    validate_connector,
)
from enkictl.lifecycle import Installation
from enkictl.plugins import PluginGroup
from enkictl.render import Deployment
from enkictl.tools import Runner

app = typer.Typer(
    cls=PluginGroup,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="Configure and deploy enki.stack with Helm and Kustomize.",
)
component_app = typer.Typer(no_args_is_help=True, help="Install, remove and list components.")
app.add_typer(component_app, name="component")
model_app = typer.Typer(no_args_is_help=True, help="Install and manage supported models.")
app.add_typer(model_app, name="model")
COMPONENTS = {**REGISTRY, **OPTIONAL_COMPONENTS}
DEFAULT = Path("profiles/local/profile.yaml")


def component_order(names: list[str]) -> list[str]:
    ordered: list[str] = []
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name not in REGISTRY and name not in OPTIONAL_COMPONENTS:
            raise StackError(f"Unknown component: {name}; choose from {', '.join(COMPONENTS)}")
        if name in visiting:
            raise StackError(f"Component dependency cycle at {name}")
        if name in ordered:
            return
        visiting.add(name)
        dependencies = (
            REGISTRY[name].dependencies
            if name in REGISTRY
            else OPTIONAL_COMPONENTS[name].dependencies
        )
        for dependency in dependencies:
            visit(dependency)
        visiting.remove(name)
        ordered.append(name)

    for name in names:
        visit(name)
    return ordered


def guarded(function):
    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                typer.echo(f"Error: {'.'.join(map(str, error['loc']))}: {error['msg']}", err=True)
            raise typer.Exit(1) from None
        except StackError as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(1) from None
        except (OSError, ValueError, KeyError) as exc:
            typer.echo(
                f"Error: {type(exc).__name__}; invalid local state or tool response "
                "(details withheld to protect credentials)",
                err=True,
            )
            raise typer.Exit(1) from None

    return wrapped


def prompt(label: str, default: str = "", secret: bool = False) -> str:
    if sys.stdin.isatty():
        answer = (
            questionary.password(label, default=default).ask()
            if secret
            else questionary.text(label, default=default).ask()
        )
        if answer is None:
            raise typer.Abort()
        return answer
    return typer.prompt(
        label,
        default=default,
        hide_input=secret,
        show_default=bool(default) and not secret,
    )


def prompt_choice(label: str, choices: list[str], default: str) -> str:
    if sys.stdin.isatty():
        answer = questionary.select(label, choices=choices, default=default).ask()
        if answer is None:
            raise typer.Abort()
        return answer
    answer = typer.prompt(f"{label} ({'/'.join(choices)})", default=default)
    if answer not in choices:
        raise StackError(f"Choose one of: {', '.join(choices)}")
    return answer


def prompt_confirm(label: str, default: bool = False) -> bool:
    if sys.stdin.isatty():
        answer = questionary.confirm(label, default=default).ask()
        if answer is None:
            raise typer.Abort()
        return answer
    return typer.confirm(label, default=default)


def prompt_selection(label: str, available: list[str], selected: list[str]) -> list[str]:
    if sys.stdin.isatty():
        checkbox_prompt = questionary.checkbox(
            label,
            choices=[
                questionary.Choice(name, value=name, checked=name in selected) for name in available
            ],
            instruction="Use arrow keys to move, <space> to select, <i> to invert",
        )
        checkbox_prompt.application.key_bindings.remove("a")
        answer = checkbox_prompt.ask()
        if answer is None:
            raise typer.Abort()
        return answer
    default = ", ".join(selected) or "none"
    value = prompt(f"{label} (comma-separated: {', '.join(available)}; or none)", default)
    if value.strip().lower() == "none":
        return []
    return list(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))


def local_inventory(profile: Path, root: Path | None) -> Installation:
    config = Configuration(profile, load_connector=False, targets=[])
    deployment = Deployment(
        config, stack_root(root, []), Runner(config.profile.context), targets=[]
    )
    return Installation(deployment)


@app.command("init")
@guarded
def initialize(
    targets: list[str] | None = typer.Option(
        None, "--component", help="Component to select; repeat to select multiple."
    ),
    profile: Path = typer.Option(
        DEFAULT, "--profile", "-p", help="Profile YAML to create or revise."
    ),
) -> None:
    """Collect only relevant settings, then review and revise before saving."""
    profile = profile.resolve()
    old = read_yaml(profile) if profile.exists() else {}
    if old and not prompt_confirm(f"Revise existing profile {profile}?"):
        raise typer.Abort()
    secret_path = profile.parent / "secrets.yaml"
    secret_values = Secrets.model_validate(read_yaml(secret_path) if secret_path.exists() else {})
    inventory_path = profile.parent / "inventory.yaml"
    inventory = read_yaml(inventory_path) if inventory_path.exists() else {}
    if not isinstance(inventory, dict):
        raise StackError(f"Invalid installation inventory at {inventory_path}")
    if inventory and inventory.get("schema_version") != 2:
        raise StackError(f"Unsupported inventory schema at {inventory_path}")
    desired = inventory.get("desired", {})
    if not isinstance(desired, dict):
        raise StackError(f"Invalid desired selection in {inventory_path}")
    for key in ("components", "addons"):
        if key in desired and (
            not isinstance(desired[key], list)
            or any(not isinstance(item, str) for item in desired[key])
        ):
            raise StackError(f"Invalid desired {key} selection in {inventory_path}")
    draft = dict(old or {})
    connector_text = ""
    selected_components = (
        list(targets)
        if targets is not None
        else list(desired["components"])
        if "components" in desired
        else defaults(draft.get("gpu", "operator"))
    )
    component_selection_is_explicit = targets is not None or "components" in desired
    selected_components.extend(desired.get("addons", []))
    selected_components = list(dict.fromkeys(selected_components))
    needed = [name for name in component_order(selected_components) if name in REGISTRY]
    section = "all"
    while True:
        if section in {"all", "platform"}:
            platform = prompt_choice(
                "Target", ["dgx-spark"], draft.get("platform", "dgx-spark")
            )
            current = draft.get("context", "")
            if not current:
                # Init remains usable without kubectl or a reachable API.
                try:
                    current = Runner("").run(["kubectl", "config", "current-context"]).strip()
                except StackError:
                    typer.echo("No local current kubecontext available; enter its name explicitly.")
            draft.update(
                schema_version=1,
                platform=platform,
                context=prompt("Kubecontext", current),
            )
            draft["gpu"] = prompt_choice(
                "GPU management",
                ["operator", "existing", "none"],
                draft.get("gpu", "operator"),
            )
            if section == "all" and not component_selection_is_explicit:
                selected_components = defaults(draft["gpu"])
                needed = [name for name in component_order(selected_components) if name in REGISTRY]
        if section in {"all", "selection"}:
            try:
                selected_components = prompt_selection(
                    "Components to install", list(COMPONENTS), selected_components
                )
                component_selection_is_explicit = True
                ordered = component_order(selected_components)
                needed = [name for name in ordered if name in REGISTRY]
                if "librechat" in selected_components:
                    selected_components = list(dict.fromkeys([*selected_components, "auth"]))
                    ordered = component_order(selected_components)
                    needed = [name for name in ordered if name in REGISTRY]
            except StackError as exc:
                typer.echo(f"Error: {exc}")
                section = "selection"
                continue
        if section in {"all", "platform", "selection"} and (
            any(name != "gpu-operator" for name in selected_components)
        ):
            draft["domain"] = prompt("Base domain", draft.get("domain", ""))
        if section in {"all", "tls"} and "certificates" in needed:
            previous = draft.get("tls") or {}
            mode = prompt_choice(
                "Certificate mode",
                ["azure", "cloudflare", "self-signed"],
                previous.get("mode", "cloudflare"),
            )
            tls = {"mode": mode}
            if mode in {"azure", "cloudflare"}:
                tls.update(
                    acme_email=prompt("ACME registration email", previous.get("acme_email", "")),
                    environment=prompt(
                        "ACME environment (production/staging)",
                        previous.get("environment", "production"),
                    ),
                    dns_zone=prompt(
                        "Authoritative DNS zone", previous.get("dns_zone", draft["domain"])
                    ),
                )
                if mode == "azure":
                    azure = previous.get("azure", {})
                    tls["azure"] = {
                        key: prompt(label, azure.get(key, ""))
                        for key, label in (
                            ("subscription_id", "Azure subscription ID"),
                            ("tenant_id", "Azure tenant ID"),
                            ("client_id", "Service principal client ID"),
                            ("resource_group", "DNS zone resource group"),
                        )
                    }
                    secret_values.azure_client_secret = prompt(
                        "Azure client secret", secret_values.azure_client_secret or "", True
                    )
                    typer.echo("Grant this principal DNS Zone Contributor on this DNS zone only.")
                else:
                    secret_values.cloudflare_api_token = prompt(
                        "Cloudflare API token", secret_values.cloudflare_api_token or "", True
                    )
                    typer.echo("Token needs Zone DNS Edit and Zone Read scoped to this zone.")
            elif mode == "self-signed":
                typer.echo(
                    "Self-signed: manually trust the exported public certificate on browsers, "
                    "external machines and nodes. Managed components receive trust automatically."
                )
            draft["tls"] = tls
        if section in {"all", "auth"} and "auth" in needed:
            auth = draft.get("auth") or {}
            existing_connector = profile.parent / auth.get("connector", "connector.yaml")
            source = prompt_choice(
                "Identity provider (GitHub/Entra/file use Dex; external connects directly)",
                ["github", "entra", "file", "external"],
                "external"
                if auth.get("mode") == "external"
                else "file"
                if existing_connector.exists()
                else "github",
            )
            external = None
            if source == "external":
                previous = auth.get("external") or {}
                external = {
                    key: prompt(label, previous.get(key, ""))
                    for key, label in (
                        ("issuer", "OIDC issuer URL"),
                        ("authorization_endpoint", "OIDC authorization endpoint"),
                        ("token_endpoint", "OIDC token endpoint"),
                        ("userinfo_endpoint", "OIDC userinfo endpoint"),
                        ("jwks_uri", "OIDC JWKS URL"),
                    )
                }
                external["scopes"] = prompt(
                    "OIDC scopes", previous.get("scopes", "openid profile email groups")
                )
                clients = []
                if "monitoring" in needed:
                    clients.append(("grafana", "grafana", "/login/generic_oauth"))
                if "zot" in needed:
                    clients.extend(
                        [
                            ("zot", "zot-ui", "/oauth2/callback"),
                            ("zot", "zot-ui", "/zot/auth/callback/oidc"),
                        ]
                    )
                if "librechat" in selected_components:
                    clients.extend(
                        [
                            ("librechat", "chat", "/oauth/openid/callback"),
                            ("bundler", "bundler", "/oauth2/callback"),
                        ]
                    )
                external["clients"] = dict(previous.get("clients", {}))
                for name, host, callback in clients:
                    typer.echo(
                        f"Register {name} callback: https://{host}.{draft['domain']}{callback}"
                    )
                for name in dict.fromkeys(name for name, _, _ in clients):
                    external["clients"][name] = prompt(
                        f"OIDC {name} client ID", external["clients"].get(name, "")
                    )
                    secret_values.external_oidc[name] = prompt(
                        f"OIDC {name} client secret",
                        secret_values.external_oidc.get(name, ""),
                        True,
                    )
                connector_text = ""
            elif source == "file":
                connector_path = (
                    Path(prompt("Dex connector YAML file", str(existing_connector)))
                    .expanduser()
                    .resolve()
                )
                connector = read_yaml(connector_path)
            elif source == "github":
                org = prompt("GitHub organization")
                teams = prompt("GitHub allowed team slugs (comma-separated)", "core,ai-users")
                connector = {
                    "connectors": [
                        {
                            "type": "github",
                            "id": "github",
                            "name": "GitHub",
                            "config": {
                                "clientID": "$GITHUB_CLIENT_ID",
                                "clientSecret": "$GITHUB_CLIENT_SECRET",
                                "redirectURI": "@DEX_ISSUER@/callback",
                                "teamNameField": "slug",
                                "orgs": [
                                    {"name": org, "teams": [t.strip() for t in teams.split(",")]}
                                ],
                            },
                        }
                    ]
                }
            elif source == "entra":
                tenant = prompt("Entra tenant ID")
                groups = prompt("Entra allowed group object IDs (comma-separated)")
                connector = {
                    "connectors": [
                        {
                            "type": "microsoft",
                            "id": "entra",
                            "name": "Microsoft Entra ID",
                            "config": {
                                "clientID": "$ENTRA_CLIENT_ID",
                                "clientSecret": "$ENTRA_CLIENT_SECRET",
                                "redirectURI": "@DEX_ISSUER@/callback",
                                "tenant": tenant,
                                "groupNameFormat": "id",
                                "useGroupsAsWhitelist": True,
                                "groups": [g.strip() for g in groups.split(",")],
                            },
                        }
                    ]
                }
            else:
                raise StackError("Choose github, entra, file or external")
            if source != "external":
                validate_connector(connector)
                connector_text = dump(connector)
                for key in sorted(set(REFERENCE.findall(connector_text))):
                    secret_values.connector[key] = prompt(
                        f"Connector value {key}", secret_values.connector.get(key, ""), True
                    )
            draft["auth"] = {
                "mode": "external" if external else "dex",
                "external": external,
                "connector": "connector.yaml",
                "access_group": auth.get("access_group", auth.get("hub_group", "")),
                "chat_group": prompt(
                    "LibreChat access group (empty uses access group)", auth.get("chat_group", "")
                )
                if "librechat" in selected_components
                else auth.get("chat_group", ""),
                "zot_group": prompt(
                    "Zot UI access group (empty uses access group)", auth.get("zot_group", "")
                )
                if "zot" in needed
                else auth.get("zot_group", ""),
                "grafana_viewer_group": prompt(
                    "Grafana viewer group", auth.get("grafana_viewer_group", "")
                )
                if "monitoring" in needed
                else auth.get("grafana_viewer_group", ""),
                "grafana_admin_group": prompt(
                    "Grafana admin group (empty grants nobody Admin)",
                    default=auth.get("grafana_admin_group", ""),
                )
                if "monitoring" in needed
                else auth.get("grafana_admin_group", ""),
            }
        try:
            validated = Profile.model_validate(draft)
            if "gpu-operator" in needed and validated.gpu != "operator":
                raise StackError("gpu-operator requires dgx-spark with gpu: operator")
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                typer.echo(f"Invalid {'.'.join(map(str, error['loc']))}: {error['msg']}")
            section = prompt_choice("Revise section", ["platform", "tls", "auth"], "platform")
            continue
        typer.echo("\nConfiguration review (secret values hidden):")
        typer.echo(dump(validated.model_dump(mode="json", exclude_none=True)))
        typer.echo(
            "Secrets: connector values and selected solver credentials stored in secrets.yaml."
        )
        action = prompt_choice(
            "Next action", ["save", "platform", "selection", "tls", "auth", "cancel"], "save"
        )
        if action == "cancel":
            raise typer.Abort()
        if action != "save":
            if action not in {"platform", "selection", "tls", "auth"}:
                typer.echo("Choose save, platform, selection, tls, auth or cancel.")
                continue
            section = action
            continue
        if (
            "auth" in needed
            and validated.auth
            and validated.auth.mode == "dex"
            and not connector_text
        ):
            connector_text = (profile.parent / draft["auth"]["connector"]).read_text()
        # Commit local secret material first, then the non-secret profile.
        private_write(secret_path, dump(secret_values.model_dump(exclude_none=True)))
        if connector_text:
            private_write(profile.parent / "connector.yaml", connector_text)
        private_write(profile, dump(validated.model_dump(mode="json", exclude_none=True)))
        config = Configuration(profile, load_connector=False, targets=[])
        deployment = Deployment(
            config, stack_root(None, []), Runner(config.profile.context), targets=[]
        )
        installation = Installation(deployment)
        installation.state["desired"] = {
            "components": selected_components,
        }
        installation.save()
        typer.echo(f"Saved {profile}. Secrets are local plaintext; do not commit secrets.yaml.")
        typer.echo(f"Saved installation selections to {installation.path}.")
        return


def prepare(
    profile: Path,
    root: Path | None,
    charts: bool = True,
    targets: list[str] | None = None,
    compose: bool = True,
) -> tuple[Deployment, Installation]:
    if targets:
        resolve(targets)
    config = Configuration(profile, load_connector=False, targets=targets)
    deployment = Deployment(
        config, stack_root(root, []), Runner(config.profile.context), targets=targets
    )
    installation = Installation(deployment)
    installation.plan()
    config.configure(deployment.acting)
    config.validate()
    stack_root(root, deployment.acting)
    if compose:
        deployment.compose()
    if charts:
        deployment.render_charts()
    return deployment, installation


@app.command()
@guarded
def validate(
    targets: list[str] | None = typer.Argument(None, help="Components to validate; default: core."),
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    render: bool = typer.Option(
        False, help="Also render local Kustomize assets and remote Helm charts."
    ),
    root: Path | None = typer.Option(None, "--stack-root"),
) -> None:
    """Validate configuration without accessing the Kubernetes API."""
    prepare(profile, root, charts=render, targets=targets, compose=render)
    typer.echo("Configuration valid." + (" Helm/Kustomize rendering passed." if render else ""))


def preview(deployment: Deployment) -> None:
    typer.echo(
        f"Target: {deployment.profile.context}, platform: {deployment.profile.platform}, "
        f"domain: {deployment.profile.domain}"
    )
    typer.echo("Requested: " + ", ".join(deployment.requested))
    for name in deployment.components:
        action = "reconcile/install" if name in deployment.acting else "verify installed dependency"
        origin = "requested" if name in deployment.requested else "dependency"
        typer.echo(f"  {name}: {action} ({origin})")
    for phase in phases(deployment.acting):
        releases = [r.name for r in deployment.releases if r.phase == phase]
        typer.echo(
            f"  {phase}: {len(deployment.resources[phase])} manifest resources"
            + (f"; Helm: {', '.join(releases)}" if releases else "")
        )
    typer.echo("This component plan does not include models or optional apps.")


def checked(
    profile: Path, root: Path | None, targets: list[str] | None = None
) -> tuple[Deployment, Installation]:
    typer.echo("Preparing profile and composing local manifests...")
    deployment, installation = prepare(profile, root, charts=False, targets=targets)
    p = deployment.profile
    resource_count = sum(len(resources) for resources in deployment.resources.values())
    typer.echo(
        f"Target: {p.context} ({p.platform}, {p.domain}); local composition passed "
        f"({resource_count} resources, {len(deployment.releases)} Helm releases)."
    )
    warnings = check_prerequisites(deployment, progress=lambda message: typer.echo("  " + message))
    for warning in warnings:
        typer.echo("Warning: " + warning)
    typer.echo("Checking resource conflicts...")
    installation.conflicts()
    typer.echo("Resource conflict check passed.")
    return deployment, installation


@app.command()
@guarded
def preflight(
    targets: list[str] | None = typer.Argument(None, help="Components to check; default: core."),
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
) -> None:
    """Read-only prerequisite checks, including rendering and resource conflicts."""
    deployment, _ = checked(profile, root, targets)
    preview(deployment)
    typer.echo("Preflight passed; warnings are not guarantees of external readiness.")


@component_app.command()
@guarded
def install(
    targets: list[str] | None = typer.Argument(None, help="Components to install; default: core."),
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
    dry_run: bool = typer.Option(False, help="Validate, preflight and preview without applying."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm installation noninteractively."),
    namespace: str = typer.Option("", help="LibreChat namespace (default: librechat)."),
    chart_version: str = typer.Option(CHART_VERSION, help="LibreChat Helm chart version."),
    rag_image: str = typer.Option("", help="Override the pinned RAG API image."),
    with_code_interpreter: bool = typer.Option(
        False,
        "--with-code-interpreter",
        help="Install CodeAPI and enable LibreChat code execution (requires built ARM64 images).",
    ),
    uploads_archive: Path | None = typer.Option(
        None, help="Restore an existing uploads backup tar before upgrading."
    ),
) -> None:
    """Validate, preflight, then install or reconcile selected components."""
    if targets is None:
        desired = local_inventory(profile, root).state.get("desired", {})
        if "components" in desired:
            targets = desired["components"]
            if not targets:
                raise StackError(
                    "No components selected in inventory.yaml; choose targets explicitly or "
                    "revise the init selection."
                )
        else:
            targets = defaults(local_inventory(profile, root).config.profile.gpu)
    if not targets:
        raise StackError("No components selected; choose targets explicitly.")
    if "librechat" not in targets and (
        namespace
        or chart_version != CHART_VERSION
        or rag_image
        or uploads_archive
        or with_code_interpreter
    ):
        raise StackError(
            "--namespace, --chart-version, --rag-image, --uploads-archive and "
            "--with-code-interpreter apply only to LibreChat"
        )
    run_component_install(
        targets,
        profile,
        root,
        dry_run,
        yes,
        namespace,
        chart_version,
        rag_image,
        uploads_archive,
        with_code_interpreter,
    )


def apply_components(deployment: Deployment, installation: Installation) -> None:
    try:
        installation.install()
    except StackError as exc:
        for name in deployment.acting:
            state = installation.state["components"].get(name, {})
            if state.get("status") == "installing":
                state["status"] = "failed"
        installation.save()
        raise StackError(
            f"Install phase {installation.state.get('phase', 'bootstrap')}: {exc}. "
            f"Partial inventory retained at {installation.path}; rerun after correcting the cause"
        ) from None
    typer.echo(f"Components installed. Inventory: {installation.path}")
    if "certificates" in deployment.acting:
        typer.echo(
            "Public certificate: " + str(installation.path.parent / "platform-certificate.crt")
        )


def run_component_install(
    targets: list[str],
    profile: Path,
    root: Path | None,
    dry_run: bool,
    yes: bool,
    namespace: str = "",
    chart_version: str = CHART_VERSION,
    rag_image: str = "",
    uploads_archive: Path | None = None,
    with_code_interpreter: bool = False,
) -> None:
    ordered = component_order(targets)
    inventory = local_inventory(profile, root)
    core_targets = [
        name
        for name in ordered
        if name in REGISTRY
        and (
            name in targets
            or inventory.state["components"].get(name, {}).get("status") != "installed"
        )
    ]
    optional_targets = [name for name in ordered if name in OPTIONAL_COMPONENTS]
    if "model-access" in optional_targets and (
        "model-access" in targets
        or inventory.state["components"].get("model-access", {}).get("status") != "installed"
    ):
        access = OPTIONAL_COMPONENTS["model-access"](profile=profile, root=stack_root(root, []))
        access.credentials()
    typer.echo("Component installation order: " + ", ".join(ordered))
    prepared = checked(profile, root, core_targets) if core_targets else None
    if prepared:
        preview(prepared[0])
    if (
        not dry_run
        and not yes
        and not typer.confirm(
            "Install the selected components and their dependencies on this cluster?"
        )
    ):
        raise typer.Abort()
    if prepared and not dry_run:
        apply_components(*prepared)
    pending: set[str] = set()
    for name in optional_targets:
        component_type = OPTIONAL_COMPONENTS[name]
        component = component_type(
            profile=profile,
            root=stack_root(root, []),
            **(
                {
                    "namespace": namespace or "librechat",
                    "chart_version": chart_version,
                    **({"rag_image": rag_image} if rag_image else {}),
                    "uploads_archive": uploads_archive,
                    "with_code_interpreter": with_code_interpreter,
                }
                if name == "librechat"
                else {}
            ),
        )
        if (
            name not in targets
            and component.installation.state["components"].get(name, {}).get("status")
            == "installed"
        ):
            typer.echo(f"Dependency {name} already installed; checking via its dependent.")
            continue
        unavailable = {
            dependency
            for dependency in component_type.dependencies
            if dependency in pending
            or (
                dependency in core_targets
                and inventory.state["components"].get(dependency, {}).get("status") != "installed"
            )
        }
        if dry_run and unavailable:
            component.deployment.render_charts()
            typer.echo(
                f"Component {name}: local manifests and charts rendered. Live preflight deferred "
                f"until dependencies are installed: {', '.join(sorted(unavailable))}. "
                "Component readiness has NOT been verified."
            )
            pending.add(name)
            continue
        values, db_password, warnings = component.check(
            progress=lambda message: typer.echo("  " + message)
        )
        typer.echo(
            f"Target: {component.config.profile.context}; component {name}; "
            f"namespace {getattr(component, 'namespace', name)}"
        )
        typer.echo(
            f"Rendered {sum(len(docs) for docs in component.deployment.templates.values())} "
            f"chart resources and "
            f"{sum(len(docs) for docs in component.deployment.resources.values())} component "
            "manifests."
        )
        if values.get("ENKI_GATEWAY_API_KEY") == "sk-local-vllm":
            typer.echo(
                "Warning: using placeholder gateway API key; "
                "set a real key if authentication is enabled."
            )
        if name == "librechat" and not values.get("FIRECRAWL_API_KEY"):
            typer.echo("Warning: Crawl4AI Firecrawl shim key is missing; web scraping may fail.")
        for warning in warnings:
            typer.echo("Warning: " + warning)
        if dry_run:
            pending.add(name)
            continue
        component.install(values, db_password)
        typer.echo(f"Component {name} installed. Inventory: {component.installation.path}")
    if dry_run:
        typer.echo("Dry run complete; no cluster changes made.")


@app.command("install")
@guarded
def install_profile(
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
    dry_run: bool = typer.Option(False, help="Preview the profile without applying."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm installation noninteractively."),
) -> None:
    """Install the profile's selected components."""
    inventory = local_inventory(profile, root)
    desired = inventory.state["desired"]
    targets = desired.get("components", defaults(inventory.config.profile.gpu))
    if not targets:
        raise StackError("Nothing selected in inventory.yaml; revise the init selection.")
    typer.echo(f"Profile: {profile}")
    typer.echo("Selected components: " + ", ".join(targets))
    run_component_install(targets, profile, root, dry_run, yes)
    if not dry_run:
        typer.echo("Profile installation complete.")


@app.command("uninstall")
@guarded
def uninstall_profile(
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
    purge: bool = typer.Option(
        False, help="Also remove managed data/secrets and unused owned CRDs."
    ),
    dry_run: bool = typer.Option(False, help="Preview all recorded items without deletion."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm profile removal."),
    confirm_data_loss: bool = typer.Option(
        False, help="Additional noninteractive purge confirmation."
    ),
) -> None:
    """Remove all recorded components regardless of the current selection."""
    inventory = local_inventory(profile, root)
    if not inventory.exists:
        raise StackError("No installation inventory; refusing untracked deletion")
    excluded = {"purged"} if purge else {"uninstalled", "purged"}
    targets = [
        name
        for name, state in inventory.state["components"].items()
        if state.get("status") not in excluded
    ]
    if not targets:
        typer.echo("No recorded components require removal.")
        return
    run_component_uninstall(targets, profile, root, purge, dry_run, yes, confirm_data_loss)
    if not dry_run:
        typer.echo("Profile uninstall complete.")


@component_app.command()
@guarded
def uninstall(
    targets: list[str] | None = typer.Argument(
        None, help="Components to remove; default: recorded."
    ),
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
    purge: bool = typer.Option(
        False, help="Also remove managed data/secrets and unused owned CRDs."
    ),
    dry_run: bool = typer.Option(False, help="Preview recorded resources without deletion."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm platform removal."),
    confirm_data_loss: bool = typer.Option(
        False, help="Additional noninteractive purge confirmation."
    ),
) -> None:
    """Remove tracked components; preserve data and TLS credentials by default."""
    installation = local_inventory(profile, root)
    if targets is None:
        targets = [
            name
            for name, state in installation.state["components"].items()
            if state.get("status") not in {"uninstalled", "purged"}
        ]
    if not targets:
        raise StackError("No recorded components require removal.")
    run_component_uninstall(targets, profile, root, purge, dry_run, yes, confirm_data_loss)


def run_component_uninstall(
    targets: list[str],
    profile: Path,
    root: Path | None,
    purge: bool,
    dry_run: bool,
    yes: bool,
    confirm_data_loss: bool,
) -> None:
    ordered = component_order(targets)
    selected = [name for name in reversed(ordered) if name in targets]
    core_targets = [name for name in targets if name in REGISTRY]
    config = Configuration(profile, load_connector=False, targets=core_targets)
    deployment = Deployment(
        config, stack_root(root, []), Runner(config.profile.context), core_targets
    )
    installation = Installation(deployment)
    if not installation.exists:
        raise StackError("No installation inventory; refusing untracked deletion")
    typer.echo(f"Target: {config.profile.context}; installation {installation.state['id']}")
    typer.echo("Removing: " + ", ".join(selected) + "; dependencies not selected will remain.")
    for dependent in COMPONENTS:
        if dependent in selected:
            continue
        dependencies = COMPONENTS[dependent].dependencies
        if set(dependencies) & set(selected) and installation.state["components"].get(
            dependent, {}
        ).get("status") not in {None, "uninstalled", "purged"}:
            raise StackError(
                f"Cannot remove dependency of {dependent}; remove {dependent} explicitly first"
            )
    custom_selected = [name for name in selected if name in OPTIONAL_COMPONENTS]
    if "model-embedding" in custom_selected:
        librechat = installation.state["components"].get("librechat", {}).get("status")
        if librechat not in {None, "uninstalled", "purged"} and "librechat" not in custom_selected:
            raise StackError("Cannot remove the embedding model while LibreChat is installed")
        if "librechat" in custom_selected:
            custom_selected.remove("librechat")
            custom_selected.insert(0, "librechat")
    core_selected = [name for name in selected if name in REGISTRY]
    previews = []
    for name in custom_selected:
        previews.extend(
            (name, *record) for record in installation.component_removal_preview(name, purge)
        )
    installation.bind()
    if core_selected:
        core_selected = installation.removal_targets(core_selected)
    core_records = [
        record for record in installation.state["resources"] if record["component"] in core_selected
    ]
    for record in core_records:
        keep = record["kind"] in {
            "Namespace",
            "CustomResourceDefinition",
            "PersistentVolumeClaim",
            "Secret",
        }
        action = "retain" if keep and not purge else "remove"
        if record["kind"] == "Namespace":
            action = "retain"
        if record["kind"] == "CustomResourceDefinition" and purge:
            action = "remove only if proven unused"
        previews.append(
            (
                record["component"],
                action,
                record["kind"],
                record.get("namespace", ""),
                record["name"],
            )
        )
    for component_name, action, kind, namespace_name, resource_name in previews:
        typer.echo(f"  {action}: {kind} {namespace_name}/{resource_name} ({component_name})")
    if dry_run:
        typer.echo("Preview only; no changes made.")
        return
    if not yes and not typer.confirm("Uninstall the selected components?"):
        raise typer.Abort()
    if purge:
        typer.echo(
            "Purge destroys managed credentials and PVCs; backing disk deletion follows "
            "the StorageClass reclaim policy. Local secrets.yaml is retained."
        )
        if not confirm_data_loss and not typer.confirm("Confirm permanent managed data loss?"):
            raise typer.Abort()
    for name in custom_selected:
        for warning in installation.uninstall_component(name, purge):
            typer.echo("Warning: " + warning)
    if core_selected:
        for warning in installation.uninstall(purge, core_selected):
            typer.echo("Warning: " + warning)
    typer.echo(
        "Uninstall complete. Shared namespaces and unselected components remain; "
        "removed Certificates no longer renew."
    )


@component_app.command("list")
@guarded
def list_installed_components(
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
) -> None:
    """List recorded components and their local inventory status."""
    installation = local_inventory(profile, root)
    components = installation.state["components"]
    typer.echo("Recorded components (local inventory; live health is not checked):")
    for name in sorted(components):
        typer.echo(f"  {name}: {components[name]['status']}")
    if not components:
        typer.echo("  none")


MODEL_COMPONENTS = {"default": "model-default", "embedding": "model-embedding"}


def model_component(name: str) -> str:
    if name not in MODEL_COMPONENTS:
        raise StackError(f"Unknown model: {name}; choose default or embedding")
    return MODEL_COMPONENTS[name]


@model_app.command("install")
@guarded
def install_model(
    name: str = typer.Argument("default", help="Model to install: default or embedding."),
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
    dry_run: bool = typer.Option(False, help="Preview without applying changes."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm installation noninteractively."),
) -> None:
    """Install or reconcile a supported model and its dependencies."""
    run_component_install([model_component(name)], profile, root, dry_run, yes)


@model_app.command("uninstall")
@guarded
def uninstall_model(
    name: str = typer.Argument("default", help="Model to remove: default or embedding."),
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
    dry_run: bool = typer.Option(False, help="Preview without deleting resources."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm removal noninteractively."),
) -> None:
    """Remove a model, retaining its shared cache and gateway policy."""
    run_component_uninstall([model_component(name)], profile, root, False, dry_run, yes, False)


@model_app.command("status")
@guarded
def model_status(
    profile: Path = typer.Option(DEFAULT, "--profile", "-p"),
    root: Path | None = typer.Option(None, "--stack-root"),
) -> None:
    """Show model inventory and live InferenceService readiness."""
    installation = local_inventory(profile, root)
    if installation.exists:
        installation.bind()
    for name, component in MODEL_COMPONENTS.items():
        status = installation.state["components"].get(component, {}).get("status", "not installed")
        if status != "installed":
            typer.echo(f"{name}: {status}")
            continue
        service_name = "fast" if name == "default" else "bge-embeddings"
        service = installation.runner.get("inferenceservice", service_name, "inference")
        if not service:
            typer.echo(f"{name}: installed; InferenceService missing")
            continue
        installation.check_owned(
            {
                "apiVersion": service["apiVersion"],
                "kind": service["kind"],
                "name": service_name,
                "namespace": "inference",
            },
            service,
        )
        ready = any(
            item.get("type") == "Ready" and item.get("status") == "True"
            for item in service.get("status", {}).get("conditions", [])
        )
        typer.echo(f"{name}: installed; InferenceService {'Ready' if ready else 'not Ready'}")
