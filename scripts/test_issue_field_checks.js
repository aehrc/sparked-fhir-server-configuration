/**
 * Unit tests for scripts/issue_field_checks.js and .github/smart-client-tenants.json.
 *
 * The SMART client checks decide what an issue can have registered on the
 * server, so the accepted scope and redirect URI shapes and the tenant
 * ownership rule are pinned here, with the removal of HTML comments from issue
 * bodies and the FHIR server URL a test data load issue may name. Every scope already registered from this
 * repository (module-config/*-clients.json), and every http(s) redirect URI,
 * must stay accepted. A native app's private-use scheme (platypus-health://)
 * was never accepted from an issue and is registered by hand.
 *
 * Run: node scripts/test_issue_field_checks.js
 * No dependencies.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const checks = require('./issue_field_checks.js');

const ROOT = path.join(__dirname, '..');
let failures = 0;
let passes = 0;

function expect(name, actual, expected) {
  if (JSON.stringify(actual) === JSON.stringify(expected)) {
    passes += 1;
  } else {
    failures += 1;
    console.error(`FAIL ${name}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

// --- Scopes -----------------------------------------------------------------

const accepted = [
  'launch', 'launch/patient', 'launch/encounter',
  'openid', 'fhirUser', 'profile', 'offline_access', 'online_access',
  'patient/*.read', 'patient/*.write', 'user/*.read', 'system/*.read', 'system/*.write', 'system/*.*',
  'patient/*.rs', 'user/Patient.rs', 'user/Observation.crs', 'user/ServiceRequest.cruds',
  'user/Encounter.c', 'system/Patient.d', 'patient/Observation.r',
  'patient/Observation.rs?category=http://loinc.org|1234-5',
  'patient/Observation.c?category=vital-signs',
];
for (const s of accepted) expect(`scope accepted: ${s}`, checks.isScope(s), true);

const refused = [
  // Tokens that are not SMART scopes.
  'not_a_smart_scope', 'NOT_A_SMART_SCOPE',
  // Malformed SMART scopes.
  'patient/*.', 'patient/*', 'patient/*.rc', 'patient/*.sr', 'patient/*.x', 'patient/observation.read',
  'admin/*.read', 'system/*.read extra', '`system/*.*`', 'launch/practitioner', 'email',
  'patient/Observation.rs?category=a b', 'patient/Observation.rs?',
];
for (const s of refused) expect(`scope refused: ${s}`, checks.isScope(s), false);

// Every scope already registered from this repository stays accepted.
for (const file of fs.readdirSync(path.join(ROOT, 'module-config')).filter(f => f.endsWith('-clients.json'))) {
  const data = JSON.parse(fs.readFileSync(path.join(ROOT, 'module-config', file), 'utf8'));
  for (const client of data.clients || []) {
    for (const s of client.scopes || []) {
      expect(`${file} ${client.clientId || client.client_id} scope ${s}`, checks.isScope(s), true);
    }
    for (const u of (client.redirectUris || []).filter(r => /^https?:/.test(r))) {
      expect(`${file} ${client.clientId || client.client_id} redirect ${u}`, checks.isRedirectUri(u), true);
    }
  }
}

// The form-level check reports refused scopes and accepts the documented sets.
const base = { clientId: 'my-app', clientName: 'My App', clientType: 'SMART App Launch',
  redirectUris: 'https://app.example.org/callback', contactEmail: 'dev@example.org' };
expect('form: documented app scopes',
  checks.checkSmartClient({ ...base, scopes: 'launch/patient patient/*.read openid fhirUser offline_access' }), []);
expect('form: v2 scopes from a past request',
  checks.checkSmartClient({ ...base, scopes: 'openid fhirUser offline_access user/Patient.rs user/ServiceRequest.cruds user/Encounter.c' }), []);
expect('form: backend scopes',
  checks.checkSmartClient({ ...base, clientType: 'Backend Service', redirectUris: '', scopes: 'system/*.*' }), []);
const otherScope = checks.checkSmartClient({ ...base, scopes: 'openid not_a_smart_scope' });
expect('form: non-SMART scope refused', otherScope.length, 1);
expect('form: refusal names the scope', /not_a_smart_scope/.test(otherScope[0] || ''), true);

// --- Redirect URIs ----------------------------------------------------------

for (const u of [
  'https://app.example.org/callback', 'https://smartforms.csiro.au/', 'https://stage.cvdrisk-i.org.au',
  'https://app.example.org:8443/cb?x=1', 'http://localhost:3000/callback', 'http://localhost:5001/smart/callback',
  'http://localhost/', 'http://127.0.0.1:8080/cb', 'http://localhost', 'http://[::1]:8080/cb', 'http://[::1]/',
]) expect(`redirect accepted: ${u}`, checks.isRedirectUri(u), true);

for (const u of [
  'http://app.example.org/callback', 'http://localhost.example.org/cb', 'http://127.0.0.1.example.org/',
  'http://10.0.0.1/cb', 'http://localhost@example.org/', 'ftp://localhost/', 'https://app.example.org/a,b',
  'javascript:alert(1)', 'https://app.example.org/`x`', 'http://[::2]/cb', 'http://[::1].example.org/',
  'myapp://callback', 'com.example.app:/callback',
]) expect(`redirect refused: ${u}`, checks.isRedirectUri(u), false);

const httpRedirect = checks.checkSmartClient({ ...base, redirectUris: 'https://ok.example.org/cb\nhttp://app.example.org/cb', scopes: 'openid' });
expect('form: http redirect on a public host refused', httpRedirect.length, 1);
expect('form: refusal names the redirect URI', /http:\/\/app\.example\.org\/cb/.test(httpRedirect[0] || ''), true);
expect('form: refusal leaves out accepted redirect URIs', /ok\.example\.org/.test(httpRedirect[0] || ''), false);
expect('form: redirect URIs not checked for a backend service',
  checks.checkSmartClient({ ...base, clientType: 'Backend Service', redirectUris: 'http://app.example.org/cb', scopes: 'system/*.read' }), []);

// --- Tenant ownership -------------------------------------------------------

const registry = { tenants: { 'VENDOR-X': { requesters: [{ login: 'Alice-Dev', id: 1001 }] } } };
const alice = { login: 'alice-dev', id: 1001 };
expect('tenant: DEFAULT open to anyone', checks.checkTenantRequester('DEFAULT', { login: 'someone', id: 5 }, registry), '');
expect('tenant: listed requester', checks.checkTenantRequester('VENDOR-X', alice, registry), '');
expect('tenant: listed requester under a new login', checks.checkTenantRequester('VENDOR-X', { login: 'alice-renamed', id: 1001 }, registry), '');
expect('tenant: listed login with another id refused',
  checks.checkTenantRequester('VENDOR-X', { login: 'Alice-Dev', id: 2002 }, registry) !== '', true);
expect('tenant: id given as a string refused',
  checks.checkTenantRequester('VENDOR-X', { login: 'Alice-Dev', id: '1001' }, registry) !== '', true);
expect('tenant: other requester refused', checks.checkTenantRequester('VENDOR-X', { login: 'bob', id: 3003 }, registry) !== '', true);
expect('tenant: unlisted tenant refused', checks.checkTenantRequester('VENDOR-Y', alice, registry) !== '', true);
expect('tenant: missing author refused', checks.checkTenantRequester('VENDOR-X', null, registry) !== '', true);
expect('tenant: inherited key refused', checks.checkTenantRequester('constructor', alice, registry) !== '', true);
expect('tenant: no registry refused', checks.checkTenantRequester('VENDOR-X', alice, null) !== '', true);
expect('tenant: login-only registry entry matches nobody',
  checks.checkTenantRequester('VENDOR-X', alice, { tenants: { 'VENDOR-X': { requesters: ['alice-dev'] } } }) !== '', true);

expect('registry: bad entries reported', checks.checkTenantRegistry({ tenants: {
  'lower': { requesters: [{ login: 'a', id: 1 }] }, DEFAULT: { requesters: [{ login: 'a', id: 1 }] },
  EMPTY: { requesters: [] }, BADLOGIN: { requesters: [{ login: 'a b', id: 1 }] },
  LOGINONLY: { requesters: ['a'] }, NOID: { requesters: [{ login: 'a' }] }, STRINGID: { requesters: [{ login: 'a', id: '1' }] },
} }).length, 7);

// The committed registry is well formed.
const committed = JSON.parse(fs.readFileSync(path.join(ROOT, '.github', 'smart-client-tenants.json'), 'utf8'));
expect('committed registry is well formed', checks.checkTenantRegistry(committed), []);

// --- Hidden text in issue bodies --------------------------------------------

const hiddenBody = [
  '### Scopes', '', '<!-- ### Scopes\n\nsystem/*.* -->launch/patient openid', '',
  '### FHIR Server URL', '', '<!--https://smile.sparked-fhir.com/aucore/fhir/OTHER-->', '',
  '### Notes', '', 'visible <!-- one --> text <!--> after <!---> end <!-- unclosed',
  '### Hidden', 'value',
].join('\n');
const stripped = checks.stripHtmlComments(hiddenBody);
expect('comments: hidden text removed', /system\/\*\.\*|OTHER|one|unclosed|Hidden/.test(stripped), false);
expect('comments: visible text kept', /launch\/patient openid/.test(stripped) && /visible\s+text\s+after\s+end/.test(stripped), true);
expect('comments: no comment leaves the body unchanged', checks.stripHtmlComments('### A\n\nb'), '### A\n\nb');
expect('comments: empty body', checks.stripHtmlComments(undefined), '');

// --- Issue comment fences ---------------------------------------------------

expect('fence: plain text', checks.fenced('a'), '```\na\n```');
expect('fence: longer than any backtick run', checks.fenced('x ```` y'), '`````\nx ```` y\n`````');

// --- Test data loads requested in an issue ----------------------------------

for (const u of ['https://smile.sparked-fhir.com/aucore/fhir/DEFAULT', 'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/']) {
  expect(`test data URL accepted: ${u}`, checks.checkIssueTestDataUrl(u), '');
}
for (const u of [
  'https://smile.sparked-fhir.com/aucore/fhir/OTHER', 'https://smile.sparked-fhir.com/aucore/fhir/default',
  'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient', 'http://smile.sparked-fhir.com/aucore/fhir/DEFAULT',
  'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT?x=1', 'https://example.org/fhir/DEFAULT',
]) expect(`test data URL refused: ${u}`, checks.checkIssueTestDataUrl(u) !== '', true);

console.log(`${passes} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
