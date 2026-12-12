#!/usr/bin/env python3
"""
SMART App Client Registration

Registers OpenID Connect / SMART on FHIR clients on the SmileCDR server
via the Admin JSON API.

Usage:
    # Register a SMART App Launch (public) client
    python register_smart_client.py \\
        --client-type smart-app-launch \\
        --client-id my-app \\
        --client-name "My SMART App" \\
        --redirect-uris "https://app.example.com/callback,http://localhost:3000/callback" \\
        --scopes "launch/patient patient/*.read openid fhirUser offline_access"

    # Register a Backend Service (confidential) client
    python register_smart_client.py \\
        --client-type backend-service \\
        --client-id my-backend \\
        --client-name "My Backend Service" \\
        --scopes "system/*.*"

    # Bulk register from JSON file
    python register_smart_client.py \\
        --bulk --clients-file smile/module-config/connectathon-clients.json

    # Dry run
    python register_smart_client.py \\
        --client-type smart-app-launch \\
        --client-id test-app \\
        --client-name "Test" \\
        --redirect-uris "http://localhost:3000/callback" \\
        --scopes "openid" \\
        --dry-run

    # Update existing clients with grantedAuthorities and partition access
    python register_smart_client.py \\
        --bulk --clients-file smile/module-config/connectathon-clients.json \\
        --update-existing --dry-run

Environment Variables:
    CSIRO_FHIR_AUTH_64: Base64 encoded basic auth credentials (admin account)
    SMILECDR_BASE_URL: Base URL (default: https://smile.sparked-fhir.com). The
        endpoints shown to the requester (FHIR base, well-known, authorize, token)
        are always built from this.
    SMILECDR_ADMIN_URL: Admin JSON API base the script calls, for example
        http://smilecdr-scdrnode-{node}-admin-json.smile.svc.cluster.local:9000/{node}/admin-json
        (default: <base URL>/<node>/admin-json). Every "{node}" is replaced with
        --node, so one value serves every node; the script refuses to run when
        the resulting path is not /<node>/admin-json. The registration workflows
        set it to the in-cluster Service; the public admin route is
        IP-restricted.
"""

import argparse
import copy
import json
import os
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

try:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except ImportError:
    print("Error: 'requests' library is required. Install with: pip install requests")
    sys.exit(1)


# =============================================================================
# Constants
# =============================================================================

DEFAULT_BASE_URL = "https://smile.sparked-fhir.com"

# Each node has its own smart_auth and local_security modules (from useDefaultModules).
# Clients and users must be registered per-node on that node's smart_auth module.
MODULE_ID = "smart_auth"
# aucore is the only node since the ereq and hl7au decommission (2026-08-02).
SUPPORTED_NODES = ["aucore"]
DEFAULT_NODE = "aucore"

# Node-specific configuration for SMART auth context paths and admin API paths.
# Each node's smart_auth module listens on its own context path.
NODE_CONFIG = {
    "aucore": {"smartauth_path": "aucore/smartauth", "admin_path": "aucore/admin-json"},
}


def well_known_suffix(node: str = DEFAULT_NODE) -> str:
    return f"{NODE_CONFIG[node]['smartauth_path']}/.well-known/openid-configuration"


def authorize_suffix(node: str = DEFAULT_NODE) -> str:
    return f"{NODE_CONFIG[node]['smartauth_path']}/oauth/authorize"


def token_suffix(node: str = DEFAULT_NODE) -> str:
    return f"{NODE_CONFIG[node]['smartauth_path']}/oauth/token"


def admin_json_path(node: str = DEFAULT_NODE) -> str:
    return NODE_CONFIG[node]["admin_path"]


def oidc_clients_path(node: str = DEFAULT_NODE) -> str:
    return f"openid-connect-clients/{node}/{MODULE_ID}"

DEFAULT_SMART_APP_SCOPES = [
    "launch/patient", "patient/*.read", "openid", "fhirUser", "offline_access"
]
DEFAULT_BACKEND_SCOPES = ["system/*.read"]

# SmileCDR partition name used in the FHIR endpoint
DEFAULT_PARTITION = "DEFAULT"


def fhir_base_suffix(node: str = DEFAULT_NODE, tenant: str = DEFAULT_PARTITION) -> str:
    """Return the FHIR base URL path for a given node and tenant."""
    return f"{node}/fhir/{tenant}"


# =============================================================================
# Data Classes
# =============================================================================

@dataclass
class RegistrationResult:
    client_id: str
    client_name: str
    client_type: str
    success: bool
    status_code: Optional[int] = None
    error_message: Optional[str] = None
    client_secret: Optional[str] = None
    already_exists: bool = False
    updated: bool = False
    dry_run: bool = False
    tenant: str = DEFAULT_PARTITION
    # What a single registration asked for, echoed back to the requester.
    scopes: List[str] = field(default_factory=list)
    redirect_uris: List[str] = field(default_factory=list)


@dataclass
class RegistrationSummary:
    total: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    updated: int = 0
    duration_seconds: float = 0.0
    dry_run: bool = False
    results: List[RegistrationResult] = field(default_factory=list)
    base_url: str = DEFAULT_BASE_URL
    target_node: str = DEFAULT_NODE
    tenant: str = DEFAULT_PARTITION


# =============================================================================
# Permission Mapping
# =============================================================================

# A SMART v2 permission string: c, r, u, d, s, in that order, at least one.
V2_PERMISSIONS = re.compile(r"c?r?u?d?s?")


def system_scope_access(scope: str) -> Tuple[bool, bool]:
    """Return (read, write) for one scope, as a backend client's grant.

    Only system/ scopes count: a backend client has no patient or user context.
    The access mode is the text after the last "." of the scope, with any v2
    query ("?category=...") removed first:

    - SMART v1: "read" is read, "write" is write, "*" is both.
    - SMART v2: a permission string in "cruds" order; "r" (read) and "s"
      (search) are read, "c" (create), "u" (update) and "d" (delete) are write.

    Anything else grants nothing.
    """
    if not scope.startswith("system/"):
        return False, False
    resource_part = scope.split("?", 1)[0]
    if "." not in resource_part:
        return False, False
    mode = resource_part.rsplit(".", 1)[1]
    if mode == "read":
        return True, False
    if mode == "write":
        return False, True
    if mode == "*":
        return True, True
    if mode and V2_PERMISSIONS.fullmatch(mode):
        return bool(set(mode) & set("rs")), bool(set(mode) & set("cud"))
    return False, False


def scopes_to_authorities(scopes: List[str], tenant: str = DEFAULT_PARTITION) -> List[Dict]:
    """Map SMART scopes to SmileCDR permissions for backend service clients.

    Backend Service clients need explicit permissions because there is no user
    in the Client Credentials flow. Without these, tokens will authenticate
    but all FHIR requests return 403.

    SMART App Launch clients do NOT need this: their permissions come from the
    user who logs in and authorizes the app.

    Note: The SmileCDR Admin JSON API uses the field name "permissions" (not
    "grantedAuthorities") for OIDC client permission definitions.
    """
    authorities = [
        {"permission": "ROLE_FHIR_CLIENT"},
        {"permission": "FHIR_CAPABILITIES"},
        {"permission": "FHIR_ACCESS_PARTITION_NAME", "argument": tenant},
    ]

    has_read = False
    has_write = False

    for scope in scopes:
        read, write = system_scope_access(scope)
        has_read = has_read or read
        has_write = has_write or write

    if has_read:
        authorities.append({"permission": "FHIR_ALL_READ"})
    if has_write:
        authorities.append({"permission": "FHIR_ALL_WRITE"})
        authorities.append({"permission": "FHIR_TRANSACTION"})
        # FHIR_ALL_WRITE covers create and update only. DELETE is a separate
        # permission in Smile CDR, so without this a client with system/*.* gets
        # 403 on every delete, which breaks any create-test-teardown workflow.
        # A SMART v1 ".write" scope covers create, update and delete, and any
        # of v2's c, u or d maps to this same write grant.
        # This is only safe because a write-capable backend client can no longer
        # be registered against DEFAULT (see default_write_refusal): delete
        # authority is always confined to the client's own tenant.
        authorities.append({"permission": "FHIR_ALL_DELETE"})

    return authorities


PARTITION_PERMISSION = "FHIR_ACCESS_PARTITION_NAME"


def merge_authorities(existing: List[Dict], new: List[Dict]) -> List[Dict]:
    """Merge computed authorities into a client's existing ones for --update-existing.

    Other permissions are kept and missing ones added. Partition grants are
    REPLACED, not appended: a client registered on DEFAULT and later updated
    with --tenant X would otherwise hold X and DEFAULT as two
    FHIR_ACCESS_PARTITION_NAME authorities, the one shape for which Smile CDR
    lets a non-partitionable write through a tenant base reach DEFAULT (see
    docs/consent-service-rollout.md, "Non-partitionable types").
    """
    new_partitions = [a for a in new if a.get("permission") == PARTITION_PERMISSION]
    merged = [
        a for a in existing
        if not (new_partitions and a.get("permission") == PARTITION_PERMISSION)
    ]
    keys = {(a.get("permission"), a.get("argument")) for a in merged}
    for auth in new:
        key = (auth.get("permission"), auth.get("argument"))
        if key not in keys:
            merged.append(auth)
            keys.add(key)
    return merged


def default_write_refusal(client_type: str, scopes: List[str], tenant: str) -> Optional[str]:
    """Return a refusal reason if this registration would grant DEFAULT write.

    DEFAULT holds the curated shared dataset and is read-only for participants
    under ADR 0001. Smile CDR's FHIR_ACCESS_PARTITION_NAME gates reads and writes
    together, so a client granted DEFAULT plus FHIR_ALL_WRITE can write the shared
    data. The DEFAULT read-only consent service (ADR 0001 point 6,
    smile/module-config/consent-default-readonly.js) has been enforcing on aucore since
    2026-08-19 and rejects those writes at request time; this check keeps such a
    grant from being created in the first place, so DEFAULT does not depend on
    the consent service alone.

    Only backend-service clients are checked: SMART App Launch clients carry no
    permissions of their own and inherit them from the user who logs in.
    """
    if client_type != "backend-service":
        return None

    partitions = {p.strip().upper() for p in tenant.split(",") if p.strip()}
    if DEFAULT_PARTITION not in partitions:
        return None

    grants_write = any(
        a["permission"] == "FHIR_ALL_WRITE" for a in scopes_to_authorities(scopes)
    )
    if not grants_write:
        return None

    return (
        f"scopes {scopes} grant write on the shared {DEFAULT_PARTITION} tenant, which is "
        "read-only for participants under ADR 0001. Give the client its own tenant "
        "(--tenant VENDOR-X), or pass --allow-default-write if this is a curator client."
    )


# =============================================================================
# Payload Builders
# =============================================================================

def build_smart_app_launch_payload(
    client_id: str,
    client_name: str,
    redirect_uris: List[str],
    scopes: List[str],
    node_id: str = DEFAULT_NODE,
    access_token_timeout: int = 3600,
    refresh_token_timeout: int = 86400,
) -> Dict:
    """Build payload for a SMART App Launch (public) client.

    Public clients use Authorization Code + PKCE, no client secret.
    Suitable for browser-based or mobile SMART apps.
    """
    return {
        "nodeId": node_id,
        "moduleId": MODULE_ID,
        "clientId": client_id,
        "clientName": client_name,
        "enabled": True,
        "allowedGrantTypes": ["AUTHORIZATION_CODE", "REFRESH_TOKEN"],
        "secretRequired": False,
        "fixedScope": False,
        "scopes": scopes,
        "autoApproveScopes": [],
        "autoGrantScopes": [],
        "registeredRedirectUris": redirect_uris,
        "accessTokenValiditySeconds": access_token_timeout,
        "refreshTokenValiditySeconds": refresh_token_timeout,
        "canIntrospectOwnTokens": True,
        "canIntrospectAnyTokens": False,
        "canReissueTokens": True,
        "alwaysRequireApproval": False,
        "rememberApprovedScopes": True,
        "attestationAccepted": True,
    }


def build_backend_service_payload(
    client_id: str,
    client_name: str,
    scopes: List[str],
    node_id: str = DEFAULT_NODE,
    client_secret: Optional[str] = None,
    access_token_timeout: int = 3600,
    tenant: str = DEFAULT_PARTITION,
) -> Dict:
    """Build payload for a Backend Service (confidential) client.

    Confidential clients use Client Credentials grant with a secret.
    Suitable for server-to-server / machine-to-machine integration.
    """
    if client_secret is None:
        client_secret = secrets.token_urlsafe(32)

    return {
        "nodeId": node_id,
        "moduleId": MODULE_ID,
        "clientId": client_id,
        "clientName": client_name,
        "enabled": True,
        "allowedGrantTypes": ["CLIENT_CREDENTIALS"],
        "secretRequired": True,
        "clientSecrets": [{"secret": client_secret}],
        "fixedScope": True,
        "scopes": scopes,
        "autoApproveScopes": [],
        "autoGrantScopes": scopes,
        "registeredRedirectUris": [],
        "accessTokenValiditySeconds": access_token_timeout,
        "canIntrospectOwnTokens": True,
        "canIntrospectAnyTokens": False,
        "canReissueTokens": False,
        "attestationAccepted": True,
        "permissions": scopes_to_authorities(scopes, tenant=tenant),
        "_generated_secret": client_secret,
    }


# =============================================================================
# Helpers
# =============================================================================

def redact_secrets(payload: Dict) -> Dict:
    """Return a copy of the payload with secrets redacted for safe logging."""
    redacted = copy.deepcopy(payload)
    if "clientSecrets" in redacted:
        redacted["clientSecrets"] = [{"secret": "***REDACTED***"}]
    redacted.pop("_generated_secret", None)
    return redacted


def create_session(auth_header: str) -> requests.Session:
    """Create a requests session with retry logic and auth."""
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=1, status_forcelist=[500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({
        "Content-Type": "application/json",
        "Authorization": f"Basic {auth_header}",
    })
    return session


def check_admin_url_matches_node(admin_url: str, node: str) -> Optional[str]:
    """Return None when the admin URL's path is the node's admin JSON path, else an error.

    A fixed SMILECDR_ADMIN_URL that names one node, used in a loop over several
    nodes, would register every client on that one node and report it as the
    others. Refuse that instead.
    """
    expected = "/" + admin_json_path(node)
    path = urlparse(admin_url).path.rstrip("/")
    if path != expected:
        return (
            f"The admin URL {admin_url} is not node {node}'s admin JSON API (its path should be"
            f" {expected}). Use {{node}} in SMILECDR_ADMIN_URL or --admin-url so it follows --node."
        )
    return None


def check_admin_api_reachable(admin_url: str, timeout: float = 10.0,
                              attempts: int = 2, retry_delay: float = 5.0) -> Optional[str]:
    """Return None when the admin JSON API answers at all, else an error message.

    Any HTTP response counts as reachable (the unauthenticated root returns the
    API description). Only a connection failure or timeout is an error, so a
    run that cannot reach the API stops before it registers anything, with a
    message that says where the API answers from. The retry covers a runner pod
    whose IP has not yet reached the Smile pod's NetworkPolicy endpoints.
    """
    error_name = ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(retry_delay)
        try:
            requests.get(f"{admin_url}/", timeout=timeout, allow_redirects=False)
            return None
        except requests.RequestException as exc:
            error_name = exc.__class__.__name__

    message = f"Cannot reach the Smile admin JSON API at {admin_url} ({error_name}, {attempts} attempts)."
    host = urlparse(admin_url).hostname or ""
    if host.endswith(".svc") or ".svc." in host:
        message += (
            " This is the in-cluster Service address. It answers only inside the sparkey"
            " cluster, to pods that NetworkPolicy smile/allow-smilecdr-ingress admits on"
            " port 9000: the arc-runner-smile-admin runners (aehrc/sparked-argo,"
            " network-policies/phase1-ingress/smile.yaml). Run this job on"
            " arc-runner-smile-admin,"
            " or, from a CSIRO network, unset SMILECDR_ADMIN_URL to use the public route."
        )
    else:
        message += (
            " The public admin route is IP-restricted; use it from the CSIRO network"
            " or VPN (aehrc/sparked-argo docs/runbooks/admin-allowlist.md)."
        )
    return message


# =============================================================================
# Registrar
# =============================================================================

class SmartClientRegistrar:
    """Registers SMART/OIDC clients via SmileCDR Admin JSON API."""

    def __init__(self, base_url: str, auth_header: str, node_id: str = DEFAULT_NODE,
                 dry_run: bool = False, skip_existing: bool = True,
                 update_existing: bool = False, tenant: str = DEFAULT_PARTITION,
                 allow_default_write: bool = False,
                 replacement_secret: Optional[str] = None,
                 admin_url: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self.node_id = node_id
        self.tenant = tenant
        # The admin API can live at a different address from the public
        # endpoints (the in-cluster Service); base_url still drives every URL
        # shown to the requester.
        # A "{node}" in admin_url is this node, so one setting serves a loop
        # over nodes (main() refuses a URL whose path names another node).
        if admin_url:
            admin_url = admin_url.replace("{node}", node_id)
        self.admin_url = (admin_url or f"{self.base_url}/{admin_json_path(node_id)}").rstrip("/")
        self.dry_run = dry_run
        self.skip_existing = skip_existing
        self.update_existing = update_existing
        self.allow_default_write = allow_default_write
        self.replacement_secret = replacement_secret
        self.session = create_session(auth_header)

    def _client_url(self, client_id: Optional[str] = None) -> str:
        path = oidc_clients_path(self.node_id)
        if client_id:
            return f"{self.admin_url}/{path}/{client_id}"
        return f"{self.admin_url}/{path}"

    def check_client_exists(self, client_id: str) -> bool:
        """Check if an OIDC client already exists."""
        try:
            resp = self.session.get(self._client_url(client_id), timeout=30)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def get_client(self, client_id: str) -> Optional[Dict]:
        """Fetch an existing OIDC client definition."""
        try:
            resp = self.session.get(self._client_url(client_id), timeout=30)
            if resp.status_code == 200:
                return resp.json()
            return None
        except requests.RequestException:
            return None

    def update_client(self, client_id: str, payload: Dict) -> RegistrationResult:
        """Update an existing OIDC client via PUT.

        Used by --update-existing to patch in permissions and
        partition access for clients that were created before these
        fields were added to the script.
        """
        client_name = payload.get("clientName", client_id)
        client_type = "backend-service" if "CLIENT_CREDENTIALS" in payload.get("allowedGrantTypes", []) else "smart-app-launch"

        if self.dry_run:
            # Show what would change
            authorities = payload.get("permissions", [])
            auth_summary = ", ".join(a["permission"] for a in authorities) if authorities else "none"
            print(f"  [DRY RUN] Would update: {client_id} ({client_type})")
            print(f"  permissions: [{auth_summary}]")
            return RegistrationResult(
                client_id=client_id,
                client_name=client_name,
                client_type=client_type,
                success=True,
                updated=True,
                dry_run=True,
            )

        try:
            resp = self.session.put(
                self._client_url(client_id),
                json=payload,
                timeout=30,
            )

            if resp.status_code in (200, 201):
                print(f"  [OK] Updated: {client_id}")
                return RegistrationResult(
                    client_id=client_id,
                    client_name=client_name,
                    client_type=client_type,
                    success=True,
                    status_code=resp.status_code,
                    updated=True,
                )
            else:
                error_detail = resp.text[:500] if resp.text else "No response body"
                print(f"  [FAIL] Update {client_id}: HTTP {resp.status_code} - {error_detail}")
                return RegistrationResult(
                    client_id=client_id,
                    client_name=client_name,
                    client_type=client_type,
                    success=False,
                    status_code=resp.status_code,
                    error_message=error_detail,
                )

        except requests.RequestException as e:
            print(f"  [ERROR] Update {client_id}: {e}")
            return RegistrationResult(
                client_id=client_id,
                client_name=client_name,
                client_type=client_type,
                success=False,
                error_message=str(e),
            )

    def _update_existing_client(self, client_id: str, tenant: Optional[str] = None) -> RegistrationResult:
        """Fetch an existing client, add permissions based on its scopes, and PUT it back.

        tenant is the client's effective tenant (a bulk file's per-client
        "tenant" key), defaulting to the registrar-level --tenant.
        """
        tenant = tenant or self.tenant
        existing = self.get_client(client_id) if not self.dry_run else None

        if not self.dry_run and existing is None:
            return RegistrationResult(
                client_id=client_id,
                client_name=client_id,
                client_type="unknown",
                success=False,
                error_message=f"Client not found: {client_id}",
            )

        if self.dry_run:
            # For dry run, we can't fetch the client, so just show what we'd do
            print(f"  [DRY RUN] Would fetch and update: {client_id}")
            print(f"  Would set permissions based on client's scopes")
            return RegistrationResult(
                client_id=client_id,
                client_name=client_id,
                client_type="unknown",
                success=True,
                updated=True,
                dry_run=True,
            )

        # Determine client type from grant types
        grant_types = existing.get("allowedGrantTypes", [])
        is_backend = "CLIENT_CREDENTIALS" in grant_types
        scopes = existing.get("scopes", [])

        # Compute authorities from scopes (only for backend service clients)
        if is_backend:
            new_authorities = scopes_to_authorities(scopes, tenant=tenant)
        else:
            # For SMART App Launch clients, just ensure partition access is set
            new_authorities = [
                {"permission": "FHIR_ACCESS_PARTITION_NAME", "argument": tenant},
            ]

        old_partitions = sorted(
            str(a.get("argument")) for a in existing.get("permissions") or []
            if a.get("permission") == PARTITION_PERMISSION
        )
        if old_partitions and old_partitions != [tenant]:
            print(f"  Replacing partition grant(s) {old_partitions} with [{tenant!r}]")
        existing["permissions"] = merge_authorities(existing.get("permissions") or [], new_authorities)

        # The admin API masks secrets on read, returning {"secret": "***"}. PUTting
        # that straight back sets the client's secret to the literal string "***"
        # and locks the real one out, so refuse rather than silently destroy it.
        masked = [
            s for s in existing.get("clientSecrets") or []
            if set(str(s.get("secret", ""))) == {"*"}
        ]
        if masked:
            if not self.replacement_secret:
                return RegistrationResult(
                    client_id=client_id,
                    client_name=existing.get("clientName", client_id),
                    client_type="backend-service" if is_backend else "smart-app-launch",
                    success=False,
                    tenant=tenant,
                    error_message=(
                        "the admin API masks this client's secret, so updating it in place "
                        "would overwrite the secret with '***'. Re-run with --client-secret "
                        "to set a known secret at the same time."
                    ),
                )
            existing["clientSecrets"] = [{"secret": self.replacement_secret}]

        # Note: pid MUST be kept in the payload; SmileCDR requires it for PUT.
        # Remove only truly read-only timestamp fields if present.
        for field_name in ("createdDate", "lastUpdatedDate"):
            existing.pop(field_name, None)

        return self.update_client(client_id, existing)

    def register_client(self, payload: Dict, tenant: Optional[str] = None) -> RegistrationResult:
        """Register a single OIDC client. tenant is passed on to --update-existing."""
        client_id = payload.get("clientId", "unknown")
        client_name = payload.get("clientName", client_id)
        client_type = "backend-service" if "CLIENT_CREDENTIALS" in payload.get("allowedGrantTypes", []) else "smart-app-launch"
        generated_secret = payload.pop("_generated_secret", None)

        if self.dry_run:
            print(f"  [DRY RUN] Would register: {client_id} ({client_type})")
            print(f"  Payload: {json.dumps(redact_secrets(payload), indent=2)}")
            return RegistrationResult(
                client_id=client_id,
                client_name=client_name,
                client_type=client_type,
                success=True,
                dry_run=True,
            )

        if self.check_client_exists(client_id):
            if self.update_existing:
                return self._update_existing_client(client_id, tenant)
            elif self.skip_existing:
                print(f"  [SKIP] Client already exists: {client_id}")
                return RegistrationResult(
                    client_id=client_id,
                    client_name=client_name,
                    client_type=client_type,
                    success=True,
                    already_exists=True,
                )

        try:
            resp = self.session.post(
                self._client_url(),
                json=payload,
                timeout=30,
            )

            if resp.status_code in (200, 201):
                print(f"  [OK] Registered: {client_id}")
                return RegistrationResult(
                    client_id=client_id,
                    client_name=client_name,
                    client_type=client_type,
                    success=True,
                    status_code=resp.status_code,
                    client_secret=generated_secret,
                )
            else:
                error_detail = resp.text[:500] if resp.text else "No response body"
                print(f"  [FAIL] {client_id}: HTTP {resp.status_code} - {error_detail}")
                return RegistrationResult(
                    client_id=client_id,
                    client_name=client_name,
                    client_type=client_type,
                    success=False,
                    status_code=resp.status_code,
                    error_message=error_detail,
                )

        except requests.RequestException as e:
            print(f"  [ERROR] {client_id}: {e}")
            return RegistrationResult(
                client_id=client_id,
                client_name=client_name,
                client_type=client_type,
                success=False,
                error_message=str(e),
            )

    def register_single(self, client_type: str, client_id: str, client_name: str,
                         redirect_uris: List[str], scopes: List[str],
                         tenant: Optional[str] = None) -> RegistrationResult:
        """Register a single client by type.

        tenant overrides the registrar-level tenant for this one client
        (used by bulk files with a per-client "tenant" key).
        """
        effective_tenant = tenant or self.tenant

        refusal = default_write_refusal(client_type, scopes, effective_tenant)
        if refusal and not self.allow_default_write:
            print(f"  [REFUSED] {client_id}: {refusal}")
            return RegistrationResult(
                client_id=client_id,
                client_name=client_name,
                client_type=client_type,
                success=False,
                error_message=refusal,
                tenant=effective_tenant,
            )

        if client_type == "smart-app-launch":
            payload = build_smart_app_launch_payload(client_id, client_name, redirect_uris, scopes, node_id=self.node_id)
        elif client_type == "backend-service":
            payload = build_backend_service_payload(client_id, client_name, scopes, node_id=self.node_id, tenant=effective_tenant)
        else:
            return RegistrationResult(
                client_id=client_id,
                client_name=client_name,
                client_type=client_type,
                success=False,
                error_message=f"Unknown client type: {client_type}",
            )
        result = self.register_client(payload, tenant=effective_tenant)
        result.tenant = effective_tenant
        result.scopes = list(scopes)
        result.redirect_uris = list(redirect_uris) if client_type == "smart-app-launch" else []
        return result

    def register_bulk(self, clients_file: str) -> RegistrationSummary:
        """Register multiple clients from a JSON file."""
        start_time = time.time()

        with open(clients_file, "r") as f:
            data = json.load(f)

        clients = data.get("clients", [])
        summary = RegistrationSummary(
            total=len(clients),
            dry_run=self.dry_run,
            base_url=self.base_url,
        )

        print(f"\nRegistering {len(clients)} clients from {clients_file}")
        if self.dry_run:
            print("[DRY RUN MODE - no changes will be made]\n")

        for client_def in clients:
            client_type = client_def.get("clientType", "smart-app-launch")
            client_id = client_def["clientId"]
            client_name = client_def.get("clientName", client_id)
            scopes = client_def.get("scopes", DEFAULT_SMART_APP_SCOPES)
            redirect_uris = client_def.get("redirectUris", [])
            tenant = client_def.get("tenant")

            result = self.register_single(client_type, client_id, client_name, redirect_uris, scopes, tenant=tenant)
            summary.results.append(result)

            if result.updated and result.success:
                summary.updated += 1
            elif result.success and not result.already_exists:
                summary.succeeded += 1
            elif result.already_exists:
                summary.skipped += 1
            else:
                summary.failed += 1

        summary.duration_seconds = round(time.time() - start_time, 2)
        return summary


# =============================================================================
# Summary Generators
# =============================================================================

def generate_summary_markdown(summary: RegistrationSummary) -> str:
    """Generate markdown summary for issue comments / GitHub Actions step summary."""
    mode = " (DRY RUN)" if summary.dry_run else ""
    lines = [
        f"## SMART Client Registration Summary{mode}\n",
        f"| Metric | Value |",
        f"|--------|-------|",
        f"| Total | {summary.total} |",
        f"| Registered | {summary.succeeded} |",
        f"| Updated | {summary.updated} |",
        f"| Skipped (existing) | {summary.skipped} |",
        f"| Failed | {summary.failed} |",
        f"| Duration | {summary.duration_seconds}s |",
        "",
    ]

    if summary.results:
        lines.append("### Results\n")
        lines.append("| Client ID | Type | Tenant | Status |")
        lines.append("|-----------|------|--------|--------|")
        for r in summary.results:
            if r.dry_run and r.updated:
                status = "Would update"
            elif r.dry_run:
                status = "Would register"
            elif r.updated and r.success:
                status = "Updated"
            elif r.already_exists:
                status = "Skipped (exists)"
            elif r.success:
                status = "Registered"
            else:
                status = f"Failed: {r.error_message or 'Unknown error'}"
            lines.append(f"| `{r.client_id}` | {r.client_type} | `{r.tenant}` | {status} |")

    lines.append("")
    lines.append("### Endpoints\n")
    lines.append("| Endpoint | URL |")
    lines.append("|----------|-----|")
    node = summary.target_node
    # In bulk mode each client can carry its own tenant, so there is no single
    # FHIR base. List one row per distinct tenant actually registered.
    tenants = sorted({r.tenant for r in summary.results}) or [summary.tenant]
    for t in tenants:
        label = "FHIR Base" if len(tenants) == 1 else f"FHIR Base ({t})"
        lines.append(f"| {label} | `{summary.base_url}/{fhir_base_suffix(node, t)}` |")
    lines.append(f"| Well-Known | `{summary.base_url}/{well_known_suffix(node)}` |")
    lines.append(f"| Authorize | `{summary.base_url}/{authorize_suffix(node)}` |")
    lines.append(f"| Token | `{summary.base_url}/{token_suffix(node)}` |")

    return "\n".join(lines)


def generate_single_client_markdown(result: RegistrationResult, base_url: str,
                                     target_node: str = DEFAULT_NODE) -> str:
    """Generate markdown for a single client registration (for issue comments)."""
    type_label = "SMART App Launch (Public)" if result.client_type == "smart-app-launch" else "Backend Service (Confidential)"

    lines = [
        f"## SMART Client Registered\n",
        f"| Field | Value |",
        f"|-------|-------|",
        f"| Client ID | `{result.client_id}` |",
        f"| Client Name | {result.client_name} |",
        f"| Client Type | {type_label} |",
        f"| Tenant | `{result.tenant}` |",
        "",
        "### Endpoints\n",
        "| Endpoint | URL |",
        "|----------|-----|",
        f"| FHIR Base | `{base_url}/{fhir_base_suffix(target_node, result.tenant)}` |",
        f"| Well-Known | `{base_url}/{well_known_suffix(target_node)}` |",
        f"| Authorize | `{base_url}/{authorize_suffix(target_node)}` |",
        f"| Token | `{base_url}/{token_suffix(target_node)}` |",
        "",
    ]

    if result.client_type == "smart-app-launch":
        lines.extend([
            "### Next Steps",
            "1. Configure your app with the **Client ID** and endpoints above",
            "2. No client secret is needed (public client with PKCE)",
            "3. Test the authorization flow by visiting the Authorize URL",
            "4. Comment on this issue to confirm everything works",
        ])
    else:
        lines.extend([
            "### Next Steps",
            "1. Configure your app with the **Client ID** and endpoints above",
            "2. **Client Secret**: For security, the secret is NOT posted here.",
            "   Contact the repo admins to receive your client secret securely.",
            "3. Test the Client Credentials flow:",
            "   ```bash",
            f"   curl -X POST {base_url}/{token_suffix(target_node)} \\",
            '     -H "Content-Type: application/x-www-form-urlencoded" \\',
            f'     -d "grant_type=client_credentials&client_id={result.client_id}&client_secret=YOUR_SECRET"',
            "   ```",
            "4. Comment on this issue to confirm everything works",
        ])

    return "\n".join(lines)


def write_secret_file(path: Optional[str], summary: RegistrationSummary) -> None:
    """Write generated backend-service secrets to a 0600 file.

    Secrets are deliberately kept out of stdout and out of the JSON summary,
    because both end up in CI logs and issue comments. Without this file the
    generated secret is unrecoverable once the process exits: the server stores
    it hashed, so it cannot be read back and has to be reset instead.
    """
    if not path:
        return

    secrets_found = [(r.client_id, r.client_secret) for r in summary.results if r.client_secret]
    if not secrets_found:
        return

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as f:
        for client_id, secret in secrets_found:
            f.write(f"{client_id}: {secret}\n")

    print(f"\n  Wrote {len(secrets_found)} client secret(s) to {path} (mode 0600)")
    print("  Distribute securely and delete the file; the server cannot reissue it.")


def generate_summary_json(summary: RegistrationSummary) -> str:
    """Generate JSON summary for machine consumption."""
    data = {
        "total": summary.total,
        "succeeded": summary.succeeded,
        "updated": summary.updated,
        "failed": summary.failed,
        "skipped": summary.skipped,
        "duration_seconds": summary.duration_seconds,
        "dry_run": summary.dry_run,
        "results": [
            {
                "client_id": r.client_id,
                "client_name": r.client_name,
                "client_type": r.client_type,
                "success": r.success,
                "already_exists": r.already_exists,
                "updated": r.updated,
                "error_message": r.error_message,
                "tenant": r.tenant,
                "scopes": r.scopes,
                "redirect_uris": r.redirect_uris,
                # Never include client_secret in JSON summary
            }
            for r in summary.results
        ],
    }
    return json.dumps(data, indent=2)


# =============================================================================
# CLI
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Register SMART/OIDC clients on SmileCDR",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    parser.add_argument(
        "--base-url",
        default=os.getenv("SMILECDR_BASE_URL", DEFAULT_BASE_URL),
        help=f"SmileCDR base URL (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--admin-url",
        default=os.getenv("SMILECDR_ADMIN_URL") or None,
        help="Admin JSON API base URL, where every {node} is replaced with --node, for example "
             "http://smilecdr-scdrnode-{node}-admin-json.smile.svc.cluster.local:9000/{node}/admin-json "
             "(or set SMILECDR_ADMIN_URL; default: <base URL>/<node>/admin-json). "
             "Refused when its path is not /<node>/admin-json.",
    )
    parser.add_argument(
        "--auth-header",
        default=os.getenv("CSIRO_FHIR_AUTH_64"),
        help="Base64 encoded basic auth credentials (or set CSIRO_FHIR_AUTH_64 env var)",
    )

    # Single client options
    parser.add_argument("--client-type", choices=["smart-app-launch", "backend-service"],
                        help="Type of client to register")
    parser.add_argument("--client-id", help="Unique client identifier")
    parser.add_argument("--client-name", help="Human-readable client name")
    parser.add_argument("--redirect-uris", default="",
                        help="Comma-separated redirect URIs")
    parser.add_argument("--scopes", default="",
                        help="Space-separated SMART/OIDC scopes")
    parser.add_argument("--contact-email", default="",
                        help="Contact email for the app owner (metadata only)")
    parser.add_argument("--node", default=DEFAULT_NODE,
                        choices=SUPPORTED_NODES,
                        help=f"Target SmileCDR node (default: {DEFAULT_NODE}). "
                             "Registers client on this node's smart_auth module and shows matching endpoints.")
    parser.add_argument("--tenant", default=DEFAULT_PARTITION,
                        help=f"Partition name(s) the client may access, comma-separated "
                             f"(default: {DEFAULT_PARTITION}). Vendor/scenario clients should "
                             "be scoped to their tenant only; partition access gates both "
                             "reads and writes. In bulk mode a per-client \"tenant\" key "
                             "in the clients file overrides this.")

    # Bulk options
    parser.add_argument("--bulk", action="store_true",
                        help="Bulk register from JSON file")
    parser.add_argument("--clients-file",
                        help="Path to JSON file with client definitions")

    # Behavior options
    parser.add_argument("--dry-run", action="store_true", default=False,
                        help="Preview without making changes")
    parser.add_argument("--skip-existing", action="store_true", default=True,
                        help="Skip clients that already exist (default: true)")
    parser.add_argument("--no-skip-existing", dest="skip_existing", action="store_false",
                        help="Fail if client already exists")
    parser.add_argument("--update-existing", action="store_true", default=False,
                        help="Update existing clients with permissions and partition access. "
                             "The client's partition grant is REPLACED by --tenant (or the bulk "
                             "file's per-client tenant), not added to, so pass the tenant the "
                             "client should end up on.")

    # Output options
    parser.add_argument("--summary-file", default=None,
                        help="Write JSON summary to this file")
    parser.add_argument("--github-step-summary",
                        default=os.getenv("GITHUB_STEP_SUMMARY"),
                        help="Write markdown to GitHub step summary file")
    parser.add_argument("--secret-file", default=None,
                        help="Write generated backend-service client secrets to this file "
                             "(mode 0600, one 'client_id: secret' line per client). Without "
                             "this the generated secret is unrecoverable once the run ends.")
    parser.add_argument("--client-secret", default=os.getenv("SMART_CLIENT_SECRET"),
                        help="Secret to set when updating an existing backend-service client "
                             "(or set SMART_CLIENT_SECRET). Required with --update-existing on "
                             "such a client, because the admin API masks secrets on read and "
                             "writing the mask back would destroy the real one.")
    parser.add_argument("--allow-default-write", action="store_true", default=False,
                        help="Permit registering a write-capable client against the shared "
                             "DEFAULT tenant. Refused by default: DEFAULT holds the curated "
                             "dataset and is read-only for participants under ADR 0001.")

    args = parser.parse_args()

    if not args.auth_header:
        print("Error: --auth-header or CSIRO_FHIR_AUTH_64 environment variable is required")
        sys.exit(1)

    registrar = SmartClientRegistrar(
        base_url=args.base_url,
        auth_header=args.auth_header,
        node_id=args.node,
        dry_run=args.dry_run,
        skip_existing=args.skip_existing,
        update_existing=args.update_existing,
        tenant=args.tenant,
        allow_default_write=args.allow_default_write,
        replacement_secret=args.client_secret,
        admin_url=args.admin_url,
    )

    if urlparse(registrar.admin_url).scheme not in ("http", "https"):
        print(f"Error: admin URL must be http or https, got {registrar.admin_url!r}")
        sys.exit(1)
    print(f"Admin JSON API: {registrar.admin_url}")
    problem = (check_admin_url_matches_node(registrar.admin_url, args.node)
               or check_admin_api_reachable(registrar.admin_url))
    if problem:
        if os.getenv("GITHUB_ACTIONS") == "true":
            print(f"::error::{problem}")
        else:
            print(f"Error: {problem}")
        sys.exit(1)

    if args.bulk:
        if not args.clients_file:
            print("Error: --clients-file is required with --bulk")
            sys.exit(1)

        summary = registrar.register_bulk(args.clients_file)
        summary.target_node = args.node
        summary.tenant = args.tenant
        write_secret_file(args.secret_file, summary)

        # Write outputs
        md = generate_summary_markdown(summary)
        print(f"\n{md}")

        if args.github_step_summary:
            with open(args.github_step_summary, "a") as f:
                f.write(md + "\n")

        if args.summary_file:
            with open(args.summary_file, "w") as f:
                f.write(generate_summary_json(summary))

        if summary.failed > 0:
            sys.exit(1)

    else:
        if not args.client_type or not args.client_id or not args.client_name:
            print("Error: --client-type, --client-id, and --client-name are required for single registration")
            sys.exit(1)

        redirect_uris = [u.strip() for u in args.redirect_uris.split(",") if u.strip()] if args.redirect_uris else []
        scopes = args.scopes.split() if args.scopes else (
            DEFAULT_SMART_APP_SCOPES if args.client_type == "smart-app-launch" else DEFAULT_BACKEND_SCOPES
        )

        start_time = time.time()
        result = registrar.register_single(
            client_type=args.client_type,
            client_id=args.client_id,
            client_name=args.client_name,
            redirect_uris=redirect_uris,
            scopes=scopes,
        )
        duration = round(time.time() - start_time, 2)

        summary = RegistrationSummary(
            total=1,
            succeeded=1 if result.success and not result.already_exists and not result.updated else 0,
            updated=1 if result.updated and result.success else 0,
            failed=0 if result.success else 1,
            skipped=1 if result.already_exists else 0,
            duration_seconds=duration,
            dry_run=args.dry_run,
            results=[result],
            base_url=args.base_url,
            target_node=args.node,
            tenant=result.tenant,
        )
        write_secret_file(args.secret_file, summary)

        md = generate_single_client_markdown(result, args.base_url, args.node) if result.success else generate_summary_markdown(summary)
        print(f"\n{md}")

        if args.github_step_summary:
            with open(args.github_step_summary, "a") as f:
                f.write(md + "\n")

        if args.summary_file:
            with open(args.summary_file, "w") as f:
                f.write(generate_summary_json(summary))

        if not result.success:
            sys.exit(1)


if __name__ == "__main__":
    main()
