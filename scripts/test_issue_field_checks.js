/**
 * Unit tests for scripts/issue_field_checks.js and .github/smart-client-tenants.json.
 *
 * The SMART client checks decide what an issue can have registered on the
 * server, so the accepted scope and redirect URI shapes and the tenant
 * ownership rule are pinned here. Every scope already registered from this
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
  // Smile CDR scope and permission names, not SMART scopes.
  'cdr_all_user_authorities', 'ROLE_SUPERUSER', 'ROLE_FHIR_CLIENT_SUPERUSER', 'FHIR_ALL_WRITE',
  'ROLE_ADMIN_JSON',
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
const smileScope = checks.checkSmartClient({ ...base, scopes: 'openid cdr_all_user_authorities' });
expect('form: Smile scope refused', smileScope.length, 1);
expect('form: refusal names the scope', /cdr_all_user_authorities/.test(smileScope[0] || ''), true);

// --- Redirect URIs ----------------------------------------------------------

for (const u of [
  'https://app.example.org/callback', 'https://smartforms.csiro.au/', 'https://stage.cvdrisk-i.org.au',
  'https://app.example.org:8443/cb?x=1', 'http://localhost:3000/callback', 'http://localhost:5001/smart/callback',
  'http://localhost/', 'http://127.0.0.1:8080/cb', 'http://localhost',
]) expect(`redirect accepted: ${u}`, checks.isRedirectUri(u), true);

for (const u of [
  'http://app.example.org/callback', 'http://localhost.example.org/cb', 'http://127.0.0.1.example.org/',
  'http://10.0.0.1/cb', 'http://localhost@example.org/', 'ftp://localhost/', 'https://app.example.org/a,b',
  'javascript:alert(1)', 'https://app.example.org/`x`',
]) expect(`redirect refused: ${u}`, checks.isRedirectUri(u), false);

expect('form: http redirect on a public host refused',
  checks.checkSmartClient({ ...base, redirectUris: 'https://ok.example.org/cb\nhttp://app.example.org/cb', scopes: 'openid' }).length, 1);
expect('form: redirect URIs not checked for a backend service',
  checks.checkSmartClient({ ...base, clientType: 'Backend Service', redirectUris: 'http://app.example.org/cb', scopes: 'system/*.read' }), []);

// --- Tenant ownership -------------------------------------------------------

const registry = { tenants: { 'VENDOR-X': { requesters: ['Alice-Dev'] } } };
expect('tenant: DEFAULT open to anyone', checks.checkTenantRequester('DEFAULT', 'someone', registry), '');
expect('tenant: listed requester', checks.checkTenantRequester('VENDOR-X', 'alice-dev', registry), '');
expect('tenant: other requester refused', checks.checkTenantRequester('VENDOR-X', 'bob', registry) !== '', true);
expect('tenant: unlisted tenant refused', checks.checkTenantRequester('VENDOR-Y', 'alice-dev', registry) !== '', true);
expect('tenant: empty author refused', checks.checkTenantRequester('VENDOR-X', '', registry) !== '', true);
expect('tenant: inherited key refused', checks.checkTenantRequester('constructor', 'alice-dev', registry) !== '', true);
expect('tenant: no registry refused', checks.checkTenantRequester('VENDOR-X', 'alice-dev', null) !== '', true);

expect('registry: bad entries reported', checks.checkTenantRegistry({ tenants: {
  'lower': { requesters: ['a'] }, DEFAULT: { requesters: ['a'] }, EMPTY: { requesters: [] }, BADLOGIN: { requesters: ['a b'] },
} }).length, 4);

// The committed registry is well formed.
const committed = JSON.parse(fs.readFileSync(path.join(ROOT, '.github', 'smart-client-tenants.json'), 'utf8'));
expect('committed registry is well formed', checks.checkTenantRegistry(committed), []);

console.log(`${passes} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
