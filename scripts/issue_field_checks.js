// Format checks for values read from issue form bodies.
//
// The issue workflows (issue-opened.yml, issue-labeled.yml) parse free text
// out of issue forms and hand it to scripts, git and the GitHub API. Each
// check below states the shape a legitimate value has, so a stray paste (a
// sentence in the version field, a second line under a single-line input)
// stops the run with a message that names the field instead of failing later
// inside a script or producing a malformed branch, file or PR.
//
// Every function returns an array of human-readable error lines ("" fields
// that are optional and empty produce no error). Loaded from github-script
// with:
//
//   const checks = require(`${process.env.GITHUB_WORKSPACE}/scripts/issue_field_checks.js`);

'use strict';

// FHIR package ids, e.g. hl7.fhir.au.core, hl7.fhir.uv.smart-app-launch.
const PACKAGE_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
// One https URL with no whitespace, quotes or backslashes.
const HTTPS_URL = /^https:\/\/[A-Za-z0-9.-]+(:[0-9]{1,5})?(\/[^\s"'`<>\\]*)?$/;
// Redirect URIs are https on any host, or http on the loopback host only
// (localhost, 127.0.0.1 or [::1], for local development). Commas are excluded
// because the list is handed on comma-separated.
const REDIRECT_URI_HTTPS = /^https:\/\/[A-Za-z0-9.-]+(:[0-9]{1,5})?(\/[^\s,"'`<>\\]*)?$/;
const REDIRECT_URI_LOOPBACK = /^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?(\/[^\s,"'`<>\\]*)?$/;
// Single-line display text: no control characters (so no newlines).
const SINGLE_LINE = /^[^\x00-\x1f\x7f]{1,200}$/;
// Atomio feed names, e.g. hl7au-dev, reference.
const FEED_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
// Comma-separated versions, spaces allowed around the commas.
const VERSION_LIST = /^[A-Za-z0-9.+-]+(\s*,\s*[A-Za-z0-9.+-]+)*$/;
// OAuth client ids, e.g. patient-dashboard, connectathon-app-01.
const CLIENT_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
// One SMART resource scope: a context, a resource type or "*", then either a
// v1 access mode (read, write, *) or a v2 permission string (c, r, u, d, s, in
// that order, at least one), optionally followed by a v2 query such as
// ?category=http://loinc.org|1234-5.
const RESOURCE_SCOPE =
  /^(patient|user|system)\/(\*|[A-Z][A-Za-z]{0,63})\.(read|write|\*|(?=[cruds])c?r?u?d?s?)(\?[A-Za-z0-9_.:/|%=&+-]+)?$/;
// The non-resource scopes SMART App Launch and OpenID Connect define that the
// documented flows use.
const NAMED_SCOPES = new Set([
  'launch', 'launch/patient', 'launch/encounter',
  'openid', 'fhirUser', 'profile', 'offline_access', 'online_access',
]);
const EMAIL = /^[^\s@"'`<>\\,;]+@[^\s@"'`<>\\,;]+\.[^\s@"'`<>\\,;]+$/;

const TX_ACTION_TYPES = ['Add new package watch', 'Remove package watch', 'Modify existing watch'];
const TX_VERSION_MODES = ['latest', 'all', 'pinned'];
const SMART_CLIENT_TYPES = ['SMART App Launch', 'Backend Service'];

// Issue forms produce plain values: one "### Label" heading line per field,
// then the value. HTML (tags, comments, declarations, processing
// instructions, CDATA) and link reference definitions can render differently
// from their source text, so a body that holds any of them is not read at
// all: a "<" followed by a letter, "/", "!" or "?", or a line that starts
// (after any list or quote markers) with "[label]:". A plain "<", such as
// "< 5", is accepted.
const MARKUP = /<[A-Za-z/!?]/;
const LINK_REFERENCE_DEFINITION = /^[ \t>*+\-\d.)]*\[(?:\\.|[^\]\\])+\]:/m;
// A field heading: "### Label" as a whole line, up to three spaces of indent
// and an optional closing run of "#".
const FIELD_HEADING = /^ {0,3}###[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$/;
const MARKUP_MESSAGE =
  'The issue body contains HTML or a link reference definition ([label]: ...), which the automation ' +
  'does not read. Issue form fields take plain text only; edit the issue to remove it.';

// Read the fields of an issue form body. Returns { errors, field }: errors
// lists the reasons the body is not read (markup, or a field heading that
// appears more than once), and field(label) returns the value under the
// "### label" heading line, trimmed, or "" when the heading is absent or
// GitHub rendered "_No response_". Labels match case-insensitively. A caller
// stops when errors is not empty, before using any value.
function readIssueForm(body) {
  const text = String(body || '').replace(/\r\n?/g, '\n');
  const errors = [];
  if (MARKUP.test(text) || LINK_REFERENCE_DEFINITION.test(text)) errors.push(MARKUP_MESSAGE);

  const sections = new Map();
  const repeated = new Set();
  let current = null;
  for (const line of text.split('\n')) {
    const heading = FIELD_HEADING.exec(line);
    if (heading) {
      const key = heading[1].toLowerCase();
      if (sections.has(key)) repeated.add(heading[1]);
      current = sections.has(key) ? null : [];
      if (current) sections.set(key, current);
    } else if (current) {
      current.push(line);
    }
  }
  // Headings are named only when they are plain words, since some callers
  // post these lines outside a code block.
  for (const label of repeated) {
    errors.push(/^[A-Za-z0-9 ()._-]{1,100}$/.test(label)
      ? `The heading "### ${label}" appears more than once; each field must appear once.`
      : 'A field heading appears more than once; each field must appear once.');
  }

  const field = (label) => {
    const lines = sections.get(String(label).toLowerCase());
    const value = lines ? lines.join('\n').trim() : '';
    return value === '_No response_' ? '' : value;
  };
  return { errors, field };
}

// Shorten a value echoed back in an issue comment.
function clip(value, max = 200) {
  const s = String(value);
  return s.length > max ? `${s.slice(0, max)}... (${s.length - max} more characters)` : s;
}

// Field errors for an issue comment: a bulleted list in a fenced block, at
// most maxLength characters of list, well under GitHub's 65,536-character
// limit on a comment body.
function fieldErrorsBlock(lines, maxLength = 10000) {
  let text = lines.map(l => `- ${l}`).join('\n');
  if (text.length > maxLength) {
    text = `${text.slice(0, maxLength)}\n[${text.length - maxLength} more characters not shown]`;
  }
  return fenced(text);
}

// Wrap text in a fenced code block for an issue comment, with a fence longer
// than any run of backticks in the text, so the text cannot close it early.
function fenced(text) {
  const runs = String(text).match(/`+/g) || [];
  const longest = runs.reduce((n, r) => Math.max(n, r.length), 0);
  const fence = '`'.repeat(Math.max(3, longest + 1));
  return `${fence}\n${text}\n${fence}`;
}

// The first ten refused values, each shortened, for an error line.
function notAccepted(values) {
  const shown = values.slice(0, 10).map(v => clip(v, 100)).join(' ');
  return values.length > 10 ? `${shown} (and ${values.length - 10} more)` : shown;
}

function check(errors, value, pattern, message) {
  if (value && !pattern.test(value)) errors.push(message);
}

// A SMART v1 or v2 resource scope, or one of NAMED_SCOPES. Anything else is
// not accepted from an issue.
function isScope(scope) {
  return NAMED_SCOPES.has(scope) || RESOURCE_SCOPE.test(scope);
}

function isRedirectUri(uri) {
  return REDIRECT_URI_HTTPS.test(uri) || REDIRECT_URI_LOOPBACK.test(uri);
}

// IG release request (01-ig-release-request.yml). The targets igs.schema.json
// defines; each checkbox label in the form starts with one of them.
const IG_TARGETS = ['smile', 'tx-dev', 'inferno-dev', 'inferno'];
const CHECKBOX = /^- \[([ xX])\] (\S.*)$/;
// Single-line field values: printable, no control characters.
const ONE_LINE = /^[^\x00-\x1f\x7f]*$/;

// The labels of the ticked boxes of a checkboxes field. Every non-blank line
// must be a checkbox as GitHub writes it; anything else is an error.
function tickedBoxes(value, label, errors) {
  const ticked = [];
  for (const line of value.split('\n').map(l => l.trim()).filter(Boolean)) {
    const m = CHECKBOX.exec(line);
    if (!m) {
      errors.push(`${label}: every line must be one of the form's checkboxes`);
      return [];
    }
    if (m[1] !== ' ') ticked.push(m[2]);
  }
  return ticked;
}

// Read an IG release request: { errors, request }. The request holds the
// fields scripts/ig_request.py takes (package, version, targets,
// unversioned_default, source, planned); it is null when errors is not empty.
// This reads the form's shape only. ig_request.py checks the values against
// igs.schema.json and the catalogue, and refuses what does not fit.
function readIgRequest(body) {
  const form = readIssueForm(body);
  if (form.errors.length) return { errors: form.errors, request: null };
  const errors = [];
  const line = (label, max, required) => {
    const value = form.field(label);
    if (!value) {
      if (required) errors.push(`${label} is required`);
    } else if (value.length > max || !ONE_LINE.test(value)) {
      errors.push(`${label} must be a single line of at most ${max} characters`);
    }
    return value;
  };
  const pkg = line('Package ID', 128, true);
  const version = line('Version', 64, true);
  const source = line('Package source URL', 300, false);
  const planned = line('Planned publication date', 10, false);

  const targets = [];
  for (const ticked of tickedBoxes(form.field('Targets'), 'Targets', errors)) {
    const name = ticked.split(' ')[0];
    if (!IG_TARGETS.includes(name)) {
      errors.push(`Targets: "${clip(ticked, 60)}" is not one of the form's targets (${IG_TARGETS.join(', ')})`);
    } else if (!targets.includes(name)) {
      targets.push(name);
    }
  }
  if (!targets.length && !errors.some(e => e.startsWith('Targets'))) errors.push('Tick at least one target');
  const defaults = tickedBoxes(form.field('Unversioned default on aucore'), 'Unversioned default on aucore', errors);
  if (defaults.length > 1) errors.push('Unversioned default on aucore has one checkbox');

  if (errors.length) return { errors, request: null };
  return {
    errors,
    request: { package: pkg, version, targets, unversioned_default: defaults.length === 1, source, planned },
  };
}

// Terminology server content change (04-tx-content-change.yml).
function checkTxRequest({ actionType, packageId, packageListUrl, displayName, versionMode, pinnedVersions, feedName }) {
  const errors = [];
  if (actionType && !TX_ACTION_TYPES.includes(actionType)) {
    errors.push(`Action Type must be one of: ${TX_ACTION_TYPES.join(', ')}`);
  }
  check(errors, packageId, PACKAGE_ID,
    'Package ID must be a package id such as hl7.fhir.au.base (letters, digits, ".", "-", "_")');
  check(errors, packageListUrl, HTTPS_URL,
    'Package List URL must be a single https:// URL');
  check(errors, displayName, SINGLE_LINE,
    'Display Name must be a single line of at most 200 characters');
  if (versionMode && !TX_VERSION_MODES.includes(versionMode)) {
    errors.push(`Version Mode must be one of: ${TX_VERSION_MODES.join(', ')}`);
  }
  check(errors, pinnedVersions, VERSION_LIST,
    'Pinned Versions must be a comma-separated list of versions such as 6.0.0, 5.0.0');
  check(errors, feedName, FEED_NAME,
    'Feed Name must be a feed name such as hl7au-dev (letters, digits, ".", "-", "_")');
  return errors;
}

// SMART client registration (05-smart-app-registration.yml). Redirect URIs
// are checked only for SMART App Launch clients; a Backend Service client does
// not use them.
function checkSmartClient({ clientId, clientName, clientType, redirectUris, scopes, contactEmail }) {
  const errors = [];
  check(errors, clientId, CLIENT_ID,
    'Client ID must be letters, digits, ".", "-" and "_" only, for example my-smart-app');
  check(errors, clientName, SINGLE_LINE,
    'Client Name must be a single line of at most 200 characters');
  if (clientType && !SMART_CLIENT_TYPES.includes(clientType)) {
    errors.push(`Client Type must be one of: ${SMART_CLIENT_TYPES.join(', ')}`);
  }
  if (clientType === 'SMART App Launch' && redirectUris) {
    const bad = redirectUris.split('\n').map(s => s.trim()).filter(s => s && !isRedirectUri(s));
    if (bad.length) {
      errors.push(
        'Redirect URIs must be one URL per line, each https://, or http:// on localhost, 127.0.0.1 or [::1] only. ' +
        `Not accepted: ${notAccepted(bad)}`);
    }
  }
  if (scopes) {
    const bad = scopes.trim().split(/[ \t]+/).filter(s => !isScope(s));
    if (bad.length) {
      errors.push(
        'Scopes must be a space-separated list of SMART scopes, such as ' +
        'launch/patient patient/*.read openid fhirUser offline_access or system/*.read. ' +
        `Not accepted: ${notAccepted(bad)}`);
    }
  }
  check(errors, contactEmail, EMAIL,
    'Contact Email must be a single email address');
  return errors;
}

// Tenant ownership for SMART client requests. registry is the parsed
// .github/smart-client-tenants.json; author is the issue's user object
// ({ login, id }). DEFAULT is open to every requester; any other tenant must
// list the author among its requesters. Requesters are matched on the numeric
// GitHub user id, which stays with the account when its login changes; the
// login is kept beside it for people reading the file. Returns an error line,
// or "" when the request may proceed.
const TENANT_NAME = /^[A-Z0-9][A-Z0-9_-]{0,63}$/;
const GITHUB_LOGIN = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/;

function checkTenantRequester(tenant, author, registry) {
  if (tenant === 'DEFAULT') return '';
  const entry = registry && registry.tenants && Object.prototype.hasOwnProperty.call(registry.tenants, tenant)
    ? registry.tenants[tenant]
    : null;
  if (!entry) {
    return `Tenant ${tenant} is not open to registration requests from issues.`;
  }
  const login = (author && author.login) || 'unknown';
  const id = author && author.id;
  const allowed = (entry.requesters || [])
    .filter(r => r && Number.isSafeInteger(r.id))
    .map(r => r.id);
  if (!Number.isSafeInteger(id) || !allowed.includes(id)) {
    return `The issue author (${login}) is not listed as a requester for tenant ${tenant}.`;
  }
  return '';
}

// Structural check of the tenant registry, for the unit tests.
function checkTenantRegistry(registry) {
  const errors = [];
  if (!registry || !registry.tenants || typeof registry.tenants !== 'object' || Array.isArray(registry.tenants)) {
    return ['the registry must have a "tenants" object'];
  }
  for (const [name, entry] of Object.entries(registry.tenants)) {
    if (!TENANT_NAME.test(name)) errors.push(`${name}: not an upper-case partition name`);
    if (name === 'DEFAULT') errors.push('DEFAULT must not be listed; it is open to every requester');
    const requesters = entry && entry.requesters;
    if (!Array.isArray(requesters) || requesters.length === 0) {
      errors.push(`${name}: "requesters" must be a non-empty list of { "login", "id" } entries`);
    } else {
      for (const r of requesters) {
        if (!r || typeof r !== 'object' || typeof r.login !== 'string' || !GITHUB_LOGIN.test(r.login) ||
            !Number.isSafeInteger(r.id) || r.id <= 0) {
          errors.push(`${name}: ${JSON.stringify(r)} must be { "login": "<GitHub login>", "id": <numeric GitHub user id> }`);
        }
      }
    }
  }
  return errors;
}

// A FHIR server URL named in a test data load issue. Only the shared DEFAULT
// tenant on aucore (the same base as the aucore target) is accepted from an
// issue; a load into any other partition is run by a maintainer from the Load
// Test Data workflow (load-test-data.yml), whose custom_fhir_url input takes
// any partition. Returns an error line, or "" when the URL is accepted.
const AUCORE_DEFAULT_BASE = /^https:\/\/smile\.sparked-fhir\.com\/aucore\/fhir\/DEFAULT\/?$/;

function checkIssueTestDataUrl(url) {
  if (AUCORE_DEFAULT_BASE.test(url)) return '';
  return 'A test data load requested in an issue targets the shared DEFAULT tenant on aucore ' +
    '(https://smile.sparked-fhir.com/aucore/fhir/DEFAULT) only. Loads into another partition ' +
    'are run by a maintainer from the Load Test Data workflow.';
}

module.exports = {
  readIgRequest, IG_TARGETS, checkTxRequest, checkSmartClient, isScope, isRedirectUri,
  checkTenantRequester, checkTenantRegistry, readIssueForm, clip, fenced, fieldErrorsBlock, checkIssueTestDataUrl,
};
