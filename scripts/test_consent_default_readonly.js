/**
 * Unit tests for smile/module-config/consent-default-readonly.js.
 *
 * The consent service sits in front of every REST request on the node, so its
 * decision logic is worth testing before it is ever deployed. This loads the
 * real script into a sandbox with a stubbed Log global and drives
 * consentStartOperation with mock Smile CDR objects.
 *
 * What this can and cannot prove: the decision matrix is covered exactly, but
 * the accessor names on the live RequestDetailsJson are not, because that
 * object is not documented. The mocks below encode what the script is willing
 * to accept, not what the deployed build offers. Observe mode on the node is
 * what settles that; see docs/consent-service-rollout.md.
 *
 * Run: node scripts/test_consent_default_readonly.js
 * No dependencies.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SCRIPT = path.join(__dirname, '..', 'smile', 'module-config', 'consent-default-readonly.js');
const SOURCE = fs.readFileSync(SCRIPT, 'utf8');

let failures = 0;
let passes = 0;

/** Load a fresh copy of the consent script, optionally in enforcing mode. */
function load(enforce) {
  const logs = [];
  const context = {
    Log: {
      debug: (m) => logs.push(['debug', m]),
      info: (m) => logs.push(['info', m]),
      warn: (m) => logs.push(['warn', m]),
      error: (m) => logs.push(['error', m]),
    },
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: SCRIPT });
  // Set both ways, never just on: otherwise the observe-mode tests silently
  // inherit whatever the committed ENFORCE default happens to be.
  vm.runInContext(`ENFORCE = ${enforce ? 'true' : 'false'};`, context);
  return { context, logs };
}

/** Mock RequestDetailsJson exposing only the accessors named in `accessors`. */
function requestDetails(accessors) {
  const mock = {};
  for (const [name, value] of Object.entries(accessors)) {
    mock[name] = () => value;
  }
  return mock;
}

/** Mock UserSessionDetailsJson. */
function userSession(username, authorities) {
  return {
    getUsername: () => username,
    hasAuthority: (a) => (authorities || []).includes(a),
  };
}

/** Mock ClientSessionDetailsJson. */
function clientSession(clientId) {
  return { getClientId: () => clientId };
}

/**
 * Drive one request through the script and report which context service the
 * script called: 'authorized', 'rejected', or 'proceeded'.
 */
function decide(loaded, details, session, client) {
  let outcome = null;
  const contextServices = {
    authorized: () => { outcome = 'authorized'; },
    reject: () => { outcome = 'rejected'; },
    proceed: () => { outcome = 'proceeded'; },
  };
  loaded.context.consentStartOperation(details, session, contextServices, client);
  return outcome;
}

function check(name, actual, expected) {
  if (actual === expected) {
    passes++;
    console.log(`[PASS] ${name}`);
  } else {
    failures++;
    console.log(`[FAIL] ${name}: got ${actual}, expected ${expected}`);
  }
}

function checkLog(name, logs, needle, shouldMatch) {
  const found = logs.some(([, message]) => message.includes(needle));
  if (found === shouldMatch) {
    passes++;
    console.log(`[PASS] ${name}`);
  } else {
    failures++;
    console.log(`[FAIL] ${name}: ${shouldMatch ? 'expected' : 'did not expect'} a log line containing "${needle}"`);
    logs.forEach(([level, message]) => console.log(`         ${level}: ${message}`));
  }
}

// ---------------------------------------------------------------------------
// Enforcing mode: the decision matrix
// ---------------------------------------------------------------------------

console.log('--- enforcing mode ---');

const participant = userSession('platypus-demo-patient', [
  'ROLE_FHIR_CLIENT', 'FHIR_ALL_READ', 'FHIR_ALL_WRITE', 'FHIR_ACCESS_PARTITION_NAME',
]);
const superuser = userSession('admin', ['ROLE_SUPERUSER']);
const partitionAdmin = userSession('loader', ['ROLE_FHIR_CLIENT', 'FHIR_ACCESS_PARTITION_ALL']);

check('anonymous read of DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'SEARCH_TYPE', getRequestType: 'GET' }), null, null),
  'authorized');

check('anonymous write to DEFAULT is rejected',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE', getRequestType: 'POST' }), null, null),
  'rejected');

check('participant read of DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'READ', getRequestType: 'GET' }), participant, null),
  'authorized');

check('participant write to DEFAULT is rejected',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE', getRequestType: 'POST' }), participant, null),
  'rejected');

check('participant write to their own tenant is allowed',
  decide(load(true), requestDetails({ getTenantId: 'FHIRFROG', getRestOperationType: 'CREATE', getRequestType: 'POST' }), participant, clientSession('frog-runner')),
  'authorized');

check('participant delete in DEFAULT is rejected',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'DELETE', getRequestType: 'DELETE' }), participant, null),
  'rejected');

check('participant transaction against DEFAULT is rejected',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'TRANSACTION', getRequestType: 'POST' }), participant, null),
  'rejected');

check('participant transaction against their own tenant is allowed',
  decide(load(true), requestDetails({ getTenantId: 'FHIRFROG', getRestOperationType: 'TRANSACTION', getRequestType: 'POST' }), participant, null),
  'authorized');

check('POSTed search of DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'SEARCH_TYPE', getRequestType: 'POST' }), participant, null),
  'authorized');

check('capability statement on DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'METADATA', getRequestType: 'GET' }), null, null),
  'authorized');

check('superuser write to DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE', getRequestType: 'POST' }), superuser, null),
  'authorized');

check('FHIR_ACCESS_PARTITION_ALL write to DEFAULT is allowed (the data loaders)',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'UPDATE', getRequestType: 'PUT' }), partitionAdmin, null),
  'authorized');

check('backend client with no user session writing its own tenant is allowed',
  decide(load(true), requestDetails({ getTenantId: 'FHIRFROG', getRestOperationType: 'CREATE', getRequestType: 'POST' }), null, clientSession('frog-runner')),
  'authorized');

check('backend client with no user session writing DEFAULT is rejected',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE', getRequestType: 'POST' }), null, clientSession('frog-runner')),
  'rejected');

// ---------------------------------------------------------------------------
// Accessor fallbacks
// ---------------------------------------------------------------------------

console.log('--- accessor fallbacks ---');

check('partition falls back to getPartitionName',
  decide(load(true), requestDetails({ getPartitionName: 'DEFAULT', getRestOperationType: 'CREATE' }), participant, null),
  'rejected');

check('partition falls back to the URL tenant segment',
  decide(load(true), requestDetails({ getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient', getRequestType: 'POST' }), participant, null),
  'rejected');

check('URL fallback reads a non-DEFAULT tenant correctly',
  decide(load(true), requestDetails({ getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir/FHIRFROG/Patient', getRequestType: 'POST' }), participant, null),
  'authorized');

check('URL fallback ignores the query string',
  decide(load(true), requestDetails({ getRequestPath: '/aucore/fhir/DEFAULT/Patient?_count=1', getRequestType: 'GET' }), participant, null),
  'authorized');

check('write is inferred from the verb when the operation type is unknown',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRequestType: 'PATCH' }), participant, null),
  'rejected');

check('a POSTed extended operation whose name will not resolve is treated as a write',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getRequestType: 'POST' }), participant, null),
  'rejected');

check('an extended operation GET on DEFAULT is treated as a read',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getRequestType: 'GET' }), participant, null),
  'authorized');

check('an operation type in its wire-code spelling is still read as a read',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'search-type', getRequestType: 'POST' }), participant, null),
  'authorized');

const unresolvable = load(true);
check('an unresolvable partition fails open',
  decide(unresolvable, requestDetails({ getRequestType: 'POST' }), participant, null),
  'authorized');
checkLog('an unresolvable partition warns loudly', unresolvable.logs, 'could not resolve the request partition', true);

const throwing = load(true);
check('an accessor that throws does not fail the request',
  decide(throwing, { getTenantId: () => { throw new Error('no such method'); }, getRequestType: () => 'POST' }, participant, null),
  'authorized');

const hostileSession = load(true);
check('a user session whose hasAuthority throws is treated as a participant',
  decide(hostileSession,
    requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE' }),
    { getUsername: () => 'odd', hasAuthority: () => { throw new Error('unsupported'); } },
    null),
  'rejected');

// ---------------------------------------------------------------------------
// Read-only extended operations
//
// $validate is defined by FHIR as a read: it runs the validator over a body the
// caller supplied and returns an OperationOutcome, storing nothing. Classifying
// it by its POST verb rejected it on DEFAULT, which took out the whole
// "check against standards" path for anonymous and participant clients
// (aehrc/platypus#999). The operation NAME is what separates a read-only
// extended operation from a writing one, so that is what the script asks for.
// ---------------------------------------------------------------------------

console.log('--- read-only extended operations ---');

check('POST $validate on DEFAULT is allowed for a participant',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'VALIDATE', getOperation: '$validate', getRequestType: 'POST' }), participant, null),
  'authorized');

check('POST $validate on DEFAULT is allowed anonymously',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'VALIDATE', getOperation: '$validate', getRequestType: 'POST' }), null, null),
  'authorized');

check('POST $validate on DEFAULT is allowed for a curator',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'VALIDATE', getOperation: '$validate', getRequestType: 'POST' }), superuser, null),
  'authorized');

// The build reports $validate as VALIDATE today. A build that folds it in with
// the extended operations instead has to reach the same answer by name.
check('POST $validate reported as an extended operation is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: '$validate', getRequestType: 'POST' }), participant, null),
  'authorized');

check('POST $validate is allowed when only getRestOperationType says VALIDATE',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'VALIDATE', getRequestType: 'POST' }), participant, null),
  'authorized');

check('POST $expand on DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: '$expand', getRequestType: 'POST' }), participant, null),
  'authorized');

check('POST $summary on DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_INSTANCE', getOperation: '$summary', getRequestType: 'POST' }), participant, null),
  'authorized');

check('an operation name reported without its leading $ is still matched',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: 'validate', getRequestType: 'POST' }), participant, null),
  'authorized');

check('an operation name reported in upper case is still matched',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: '$VALIDATE-CODE', getRequestType: 'POST' }), participant, null),
  'authorized');

check('the name is read from getExtendedOperationName when getOperation is absent',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getExtendedOperationName: '$lookup', getRequestType: 'POST' }), participant, null),
  'authorized');

check('a getOperation that throws falls back to the conservative default',
  decide(load(true),
    { getTenantId: () => 'DEFAULT', getRestOperationType: () => 'EXTENDED_OPERATION_TYPE',
      getOperation: () => { throw new Error('no such method'); }, getRequestType: () => 'POST' },
    participant, null),
  'rejected');

// ---------------------------------------------------------------------------
// What the allowlist must still reject
//
// The allowlist is an allowlist: an operation that is not on it is a write,
// including one nobody has heard of. These are the rows that would fail if it
// were ever inverted into a denylist.
// ---------------------------------------------------------------------------

console.log('--- writes the allowlist must not exempt ---');

check('POST create on DEFAULT is still rejected for a non-curator',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE', getRequestType: 'POST' }), participant, null),
  'rejected');

check('POST $expunge on DEFAULT is still rejected for a non-curator',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: '$expunge', getRequestType: 'POST' }), participant, null),
  'rejected');

check('POST $whatever on DEFAULT is still rejected: unknown means write',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: '$whatever', getRequestType: 'POST' }), participant, null),
  'rejected');

check('POST $meta-add on DEFAULT is still rejected, though $meta is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_INSTANCE', getOperation: '$meta-add', getRequestType: 'POST' }), participant, null),
  'rejected');

check('a META_ADD operation type is a write without consulting the name',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'META_ADD', getOperation: '$meta', getRequestType: 'POST' }), participant, null),
  'rejected');

check('POST $meta on DEFAULT is allowed',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_INSTANCE', getOperation: '$meta', getRequestType: 'POST' }), participant, null),
  'authorized');

check('POST $export on DEFAULT is still rejected: it writes a job',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: '$export', getRequestType: 'POST' }), participant, null),
  'rejected');

check('POST $partition-management-create-partition on DEFAULT is still rejected',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'EXTENDED_OPERATION_SERVER', getOperation: '$partition-management-create-partition', getRequestType: 'POST' }), participant, null),
  'rejected');

// The ordering property: an operation type that already identified a write is
// never overturned by a name on the allowlist.
check('a CREATE carrying a read-only operation name is still a write',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE', getOperation: '$validate', getRequestType: 'POST' }), participant, null),
  'rejected');

check('a write to a tenant partition other than DEFAULT is still allowed',
  decide(load(true), requestDetails({ getTenantId: 'MTTEST', getRestOperationType: 'CREATE', getRequestType: 'POST' }), participant, null),
  'authorized');

check('$expunge against a tenant partition other than DEFAULT is not this script\'s business',
  decide(load(true), requestDetails({ getTenantId: 'MTTEST', getRestOperationType: 'EXTENDED_OPERATION_TYPE', getOperation: '$expunge', getRequestType: 'POST' }), participant, null),
  'authorized');

// ---------------------------------------------------------------------------
// Non-partitionable types
//
// HAPI FHIR stores SearchParameter, StructureDefinition, Questionnaire and the
// other conformance types only in DEFAULT, whatever tenant the URL names.
// Measured on aucore on 2026-11-30 from sandbox tenants: a tenant DELETE of
// SearchParameter/<id> is authorised against DEFAULT, so a principal granted
// <TENANT>,DEFAULT could delete DEFAULT's SearchParameters through its tenant
// base if the script only looked at the request tenant.
// ---------------------------------------------------------------------------

console.log('--- non-partitionable types ---');

/** A GrantedAuthority as a FHIR-JSON-like JS object. */
function jsAuthority(permission, argument) {
  return argument === undefined ? { permission } : { permission, argument };
}

/** A GrantedAuthority as a Java bean: getters only, no properties. */
function javaAuthority(permission, argument) {
  return { getPermission: () => permission, getArgument: () => (argument === undefined ? null : argument) };
}

/** A java.util.List: size() and get(i) only, never JS array members. */
function javaList(items) {
  return { size: () => items.length, get: (i) => items[i] };
}

/**
 * A sandbox participant: the permissions sparked-sandbox grants, with one
 * FHIR_ACCESS_PARTITION_NAME authority for each argument in `partitionArgs`.
 */
function sandboxParticipant(partitionArgs, shape) {
  const names = ['ROLE_FHIR_CLIENT', 'FHIR_ALL_READ', 'FHIR_ALL_WRITE', 'FHIR_ALL_DELETE', 'FHIR_TRANSACTION'];
  const session = userSession('sbx-client', names.concat(['FHIR_ACCESS_PARTITION_NAME']));
  const make = shape === 'java' ? javaAuthority : jsAuthority;
  const authorities = names.map((n) => make(n))
    .concat(partitionArgs.map((a) => make('FHIR_ACCESS_PARTITION_NAME', a)));
  if (shape === 'java') {
    session.getAuthorities = () => javaList(authorities);
  } else {
    session.authorities = authorities;
  }
  return session;
}

// Smile CDR 2026.05.R01 grants non-partitionable types only to a DEFAULT
// authority of its own (two authorities, or DEFAULT alone); DEFAULT inside a
// list (`SBX-1,DEFAULT`, the shape sparked-sandbox grants) is refused them.
const tenantOnly = sandboxParticipant(['SBX-1']);
const tenantAndDefault = sandboxParticipant(['SBX-1', 'DEFAULT']);
const tenantAndDefaultJava = sandboxParticipant(['SBX-1', ' DEFAULT '], 'java');
const tenantOnlyJava = sandboxParticipant(['SBX-1'], 'java');
const defaultInList = sandboxParticipant(['SBX-1,DEFAULT']);

/** A typed request on the SBX-1 tenant base. */
function tenantRequest(op, verb, type, extra) {
  return requestDetails(Object.assign({ getTenantId: 'SBX-1', getRestOperationType: op, getRequestType: verb, getResourceName: type }, extra || {}));
}

/** A transaction or batch request at the SBX-1 base whose body the script can read. */
function bundleRequest(op, body) {
  const mock = requestDetails({ getTenantId: 'SBX-1', getRestOperationType: op, getRequestType: 'POST' });
  if (body !== undefined) {
    mock.getResource = () => body;
  }
  return mock;
}

function jsBundle(type, entries) {
  return { resourceType: 'Bundle', type, entry: entries.map(([method, url, resource]) => {
    const e = { request: { method, url } };
    if (resource) { e.resource = { resourceType: resource }; }
    return e;
  }) };
}

/** A HAPI Bundle as a Java object: getters only, List entries, enum methods. */
function javaBundle(entries) {
  return { getEntry: () => javaList(entries.map(([method, url, resource]) => ({
    getRequest: () => ({ getMethod: () => ({ toString: () => method }), getUrl: () => url }),
    getResource: () => (resource ? { fhirType: () => resource } : null),
  }))) };
}

for (const type of ['SearchParameter', 'StructureDefinition', 'Questionnaire']) {
  check(`tenant principal DELETE of ${type} through a tenant base is rejected`,
    decide(load(true), tenantRequest('DELETE', 'DELETE', type), tenantAndDefault, clientSession('sbx-client')),
    'rejected');
  check(`tenant principal DELETE of ${type} in a transaction is rejected`,
    decide(load(true), bundleRequest('TRANSACTION', jsBundle('transaction', [['DELETE', `${type}/x`]])), tenantAndDefault, null),
    'rejected');
  check(`tenant principal DELETE of ${type} in a batch is rejected`,
    decide(load(true), bundleRequest('BATCH', jsBundle('batch', [['DELETE', `${type}/x`]])), tenantAndDefault, null),
    'rejected');
  check(`curator DELETE of ${type} through a tenant base is allowed`,
    decide(load(true), tenantRequest('DELETE', 'DELETE', type), superuser, null),
    'authorized');
  check(`curator DELETE of ${type} in a transaction is allowed`,
    decide(load(true), bundleRequest('TRANSACTION', jsBundle('transaction', [['DELETE', `${type}/x`]])), partitionAdmin, null),
    'authorized');
}

check('the rule holds for a principal without DEFAULT too (Smile would refuse it anyway)',
  decide(load(true), tenantRequest('DELETE', 'DELETE', 'SearchParameter'), tenantOnly, null),
  'rejected');

const typedRefusal = load(true);
decide(typedRefusal, tenantRequest('DELETE', 'DELETE', 'SearchParameter'), tenantAndDefault, clientSession('sbx-client'));
check('a refusal of this kind writes exactly one log line', typedRefusal.logs.length, 1);
checkLog('the log line names the type and the request tenant', typedRefusal.logs,
  'write to DEFAULT by sbx-client via sbx-client: SearchParameter is not partitionable (request tenant SBX-1), rejected', true);

const bundleRefusal = load(true);
decide(bundleRefusal, bundleRequest('TRANSACTION', jsBundle('transaction', [['POST', 'Patient', 'Patient'], ['DELETE', 'StructureDefinition/x']])), tenantAndDefault, null);
check('a bundle refusal writes exactly one log line', bundleRefusal.logs.length, 1);
checkLog('the bundle log line names the entry', bundleRefusal.logs, 'transaction entry DELETE StructureDefinition is not partitionable', true);

check('PUT of Questionnaire through a tenant base is rejected',
  decide(load(true), tenantRequest('UPDATE', 'PUT', 'Questionnaire'), tenantAndDefault, null), 'rejected');
check('POST create of SearchParameter through a tenant base is rejected',
  decide(load(true), tenantRequest('CREATE', 'POST', 'SearchParameter'), tenantAndDefault, null), 'rejected');
check('PATCH of StructureDefinition through a tenant base is rejected',
  decide(load(true), tenantRequest('PATCH', 'PATCH', 'StructureDefinition'), tenantAndDefault, null), 'rejected');
check('conditional DELETE of SearchParameter through a tenant base is rejected',
  decide(load(true), tenantRequest('DELETE', 'DELETE', 'SearchParameter', { getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir/SBX-1/SearchParameter?url=x' }), tenantAndDefault, null), 'rejected');
check('$meta-add on a SearchParameter through a tenant base is rejected',
  decide(load(true), tenantRequest('META_ADD', 'POST', 'SearchParameter', { getOperation: '$meta-add' }), tenantAndDefault, null), 'rejected');
check('$expunge on StructureDefinition through a tenant base is rejected',
  decide(load(true), tenantRequest('EXTENDED_OPERATION_TYPE', 'POST', 'StructureDefinition', { getOperation: '$expunge' }), tenantAndDefault, null), 'rejected');
check('a type missing from the allowlist (StructureMap) is treated as non-partitionable',
  decide(load(true), tenantRequest('CREATE', 'POST', 'StructureMap'), tenantAndDefault, null), 'rejected');
check('a type the server does not serve (Binary) is treated as non-partitionable',
  decide(load(true), tenantRequest('CREATE', 'POST', 'Binary'), tenantAndDefault, null), 'rejected');
check('the type falls back to the URL segment after the tenant',
  decide(load(true), requestDetails({ getRestOperationType: 'DELETE', getRequestType: 'DELETE', getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir/SBX-1/SearchParameter/x' }), tenantAndDefault, null),
  'rejected');
check('the type is read from the resourceName property when there is no getter',
  decide(load(true), Object.assign(requestDetails({ getTenantId: 'SBX-1', getRestOperationType: 'DELETE', getRequestType: 'DELETE' }), { resourceName: 'Questionnaire' }), tenantAndDefault, null),
  'rejected');
check('a non-partitionable write is rejected even when the partition does not resolve',
  decide(load(true), requestDetails({ getRestOperationType: 'DELETE', getRequestType: 'DELETE', getResourceName: 'SearchParameter' }), tenantAndDefault, null),
  'rejected');

check('tenant principal writing Patient in its tenant is allowed',
  decide(load(true), tenantRequest('CREATE', 'POST', 'Patient'), tenantAndDefault, null), 'authorized');
check('tenant principal deleting Observation in its tenant is allowed',
  decide(load(true), tenantRequest('DELETE', 'DELETE', 'Observation'), tenantAndDefault, null), 'authorized');
check('POST $validate of a Questionnaire through a tenant base is allowed (a read)',
  decide(load(true), tenantRequest('VALIDATE', 'POST', 'Questionnaire', { getOperation: '$validate' }), tenantAndDefault, null), 'authorized');
check('a transaction of partitionable writes in the tenant is allowed',
  decide(load(true), bundleRequest('TRANSACTION', jsBundle('transaction', [['POST', 'Patient', 'Patient'], ['PUT', 'Observation/o1', 'Observation'], ['DELETE', 'Encounter?identifier=x']])), tenantAndDefault, null),
  'authorized');
check('a GET entry for SearchParameter in a batch is a read and allowed',
  decide(load(true), bundleRequest('BATCH', jsBundle('batch', [['GET', 'SearchParameter?url=x'], ['POST', 'Patient', 'Patient']])), tenantAndDefault, null),
  'authorized');
check('a write entry whose type cannot be read fails closed',
  decide(load(true), bundleRequest('TRANSACTION', jsBundle('transaction', [['POST', '$process', null]])), tenantAndDefault, null),
  'rejected');
check('an entry whose url and resource disagree is judged by either',
  decide(load(true), bundleRequest('TRANSACTION', jsBundle('transaction', [['PUT', 'Patient/x', 'SearchParameter']])), tenantAndDefault, null),
  'rejected');
check('an absolute entry url is read past the tenant',
  decide(load(true), bundleRequest('TRANSACTION', jsBundle('transaction', [['DELETE', 'https://smile.sparked-fhir.com/aucore/fhir/SBX-1/SearchParameter/x']])), tenantAndDefault, null),
  'rejected');
check('a bundle body handed over as a JSON string is read',
  decide(load(true), bundleRequest('TRANSACTION', JSON.stringify(jsBundle('transaction', [['DELETE', 'Questionnaire/x']]))), tenantAndDefault, null),
  'rejected');
check('a HAPI Bundle (Java getters, List entries) is read',
  decide(load(true), bundleRequest('TRANSACTION', javaBundle([['POST', 'Patient', 'Patient'], ['DELETE', 'SearchParameter/x', null]])), tenantAndDefault, null),
  'rejected');
check('a HAPI Bundle of partitionable writes is allowed',
  decide(load(true), bundleRequest('BATCH', javaBundle([['POST', 'Patient', 'Patient'], ['PUT', 'Condition/c', 'Condition']])), tenantAndDefault, null),
  'authorized');

// The body is not documented on RequestDetailsJson, so the bundle may arrive
// unreadable. Then the principal's partition list decides.
check('unreadable bundle from a principal holding DEFAULT outright is rejected',
  decide(load(true), bundleRequest('TRANSACTION'), tenantAndDefault, null), 'rejected');
check('unreadable bundle from a principal holding DEFAULT outright (Java authorities) is rejected',
  decide(load(true), bundleRequest('BATCH'), tenantAndDefaultJava, null), 'rejected');
check('unreadable bundle from a principal holding DEFAULT alone is rejected',
  decide(load(true), bundleRequest('TRANSACTION'), sandboxParticipant(['DEFAULT']), null), 'rejected');
const unreadableLacks = load(true);
check('unreadable bundle from a principal without DEFAULT is allowed (Smile refuses DEFAULT entries)',
  decide(unreadableLacks, bundleRequest('TRANSACTION'), tenantOnlyJava, null), 'authorized');
check('unreadable bundle from a principal with DEFAULT only inside a list is allowed (Smile refuses its non-partitionable entries)',
  decide(load(true), bundleRequest('TRANSACTION'), defaultInList, null), 'authorized');
check('a readable bundle from a principal with DEFAULT inside a list is still judged by its entries',
  decide(load(true), bundleRequest('TRANSACTION', jsBundle('transaction', [['DELETE', 'SearchParameter/x']])), defaultInList, null), 'rejected');
check('a typed non-partitionable write from a principal with DEFAULT inside a list is still rejected',
  decide(load(true), tenantRequest('DELETE', 'DELETE', 'SearchParameter'), defaultInList, null), 'rejected');
check('that allowance writes one line, at debug (Platypus and the sandbox post these all day)',
  JSON.stringify(unreadableLacks.logs.map(([level]) => level)), JSON.stringify(['debug']));
checkLog('the debug line says why it was allowed', unreadableLacks.logs, 'transaction entries could not be read by sbx-client on SBX-1: allowed, the principal holds no DEFAULT grant of its own', true);
const unreadableUnknown = load(true);
check('unreadable bundle and unreadable authorities fail open',
  decide(unreadableUnknown, bundleRequest('TRANSACTION'), participant, null), 'authorized');
checkLog('that fail-open warns', unreadableUnknown.logs, 'partitions could not be read either, allowing request', true);
check('that warning is at warn level',
  unreadableUnknown.logs.length === 1 && unreadableUnknown.logs[0][0] === 'warn', true);

// An authority list that reads but whose items do not must not read as
// "no DEFAULT grant": an opaque item could be it.
const opaqueItems = Object.assign(userSession('opaque', []), { authorities: [{}, { toString: () => 'x' }] });
const opaque = load(true);
check('unreadable bundle from a principal whose authority items will not read fails open',
  decide(opaque, bundleRequest('TRANSACTION'), opaqueItems, null), 'authorized');
checkLog('and warns instead of claiming no DEFAULT grant', opaque.logs, 'partitions could not be read either', true);
checkLog('and does not log the no-DEFAULT allowance', opaque.logs, 'holds no DEFAULT grant', false);
const partlyOpaque = Object.assign(userSession('partly', []), {
  authorities: [jsAuthority('FHIR_ALL_WRITE'), { getPermission: () => { throw new Error('enum'); } }, jsAuthority('FHIR_ACCESS_PARTITION_NAME', 'SBX-1')],
});
const partly = load(true);
check('one opaque item among readable ones also fails open with a warning',
  decide(partly, bundleRequest('TRANSACTION'), partlyOpaque, null), 'authorized');
checkLog('that warning fires', partly.logs, 'partitions could not be read either', true);
check('an opaque item does not hide a readable DEFAULT grant',
  decide(load(true), bundleRequest('TRANSACTION'), Object.assign(userSession('mixed', []), {
    authorities: [{}, jsAuthority('FHIR_ACCESS_PARTITION_NAME', 'SBX-1'), jsAuthority('FHIR_ACCESS_PARTITION_NAME', 'DEFAULT')],
  }), null),
  'rejected');
check('an empty authority list reads as no DEFAULT grant',
  decide(load(true), bundleRequest('TRANSACTION'), Object.assign(userSession('empty', []), { authorities: [] }), null),
  'authorized');
check('a partition grant whose argument will not read counts as holding DEFAULT',
  decide(load(true), bundleRequest('TRANSACTION'), Object.assign(userSession('odd', []), { authorities: [{ permission: 'FHIR_ACCESS_PARTITION_NAME' }] }), null),
  'rejected');
check('a body accessor that throws falls back to the principal',
  decide(load(true), Object.assign(bundleRequest('TRANSACTION'), { getResource: () => { throw new Error('no body'); } }), tenantAndDefault, null),
  'rejected');

check('tenant principal reading SearchParameter is allowed by the script',
  decide(load(true), tenantRequest('SEARCH_TYPE', 'GET', 'SearchParameter'), tenantAndDefault, null), 'authorized');
check('tenant principal reading StructureDefinition by id is allowed by the script',
  decide(load(true), tenantRequest('READ', 'GET', 'StructureDefinition'), tenantOnly, null), 'authorized');

// A typeless write at a tenant base (a system operation) names no type the
// script can check, so the principal decides, as for an unreadable bundle.
/** A system operation posted to the SBX-1 base. */
function systemOperation(name) {
  return requestDetails({ getTenantId: 'SBX-1', getRestOperationType: 'EXTENDED_OPERATION_SERVER', getOperation: name, getRequestType: 'POST' });
}
const typelessRefusal = load(true);
check('typeless $delete-expunge at a tenant base from a principal holding DEFAULT outright is rejected',
  decide(typelessRefusal, systemOperation('$delete-expunge'), tenantAndDefault, clientSession('sbx-client')), 'rejected');
checkLog('its log line names the operation', typelessRefusal.logs,
  'write to DEFAULT by sbx-client via sbx-client: request with no resource type ($delete-expunge) and the principal holds a DEFAULT grant of its own (request tenant SBX-1), rejected', true);
check('typeless $expunge at a tenant base from a principal holding DEFAULT alone is rejected',
  decide(load(true), systemOperation('$expunge'), sandboxParticipant(['DEFAULT']), null), 'rejected');
check('a typeless POST with no operation type from a principal holding DEFAULT outright is rejected',
  decide(load(true), requestDetails({ getTenantId: 'SBX-1', getRequestType: 'POST' }), tenantAndDefault, null), 'rejected');
const resetOps = load(true);
check('typeless $delete-expunge from a tenant-only ops client is allowed (the sandbox reset)',
  decide(resetOps, systemOperation('$delete-expunge'), tenantOnlyJava, clientSession('sbx-1-ops')), 'authorized');
check('and logs only at debug', resetOps.logs.every(([level]) => level === 'debug'), true);
check('typeless $delete-expunge from a principal with DEFAULT inside a list is allowed',
  decide(load(true), systemOperation('$delete-expunge'), defaultInList, null), 'authorized');
const typelessUnknown = load(true);
check('typeless $delete-expunge with unreadable authorities fails open',
  decide(typelessUnknown, systemOperation('$delete-expunge'), participant, null), 'authorized');
checkLog('and warns', typelessUnknown.logs, 'request with no resource type ($delete-expunge) by platypus-demo-patient on SBX-1: the principal\'s partitions could not be read either', true);
check('a typeless read-only operation ($validate) is not a write and is allowed',
  decide(load(true), requestDetails({ getTenantId: 'SBX-1', getRestOperationType: 'EXTENDED_OPERATION_SERVER', getOperation: '$validate', getRequestType: 'POST' }), tenantAndDefault, null),
  'authorized');

// A resolved type name is refused unless it is on the allowlist, whatever it
// looks like; only the URL fallback decides that a request has no type.
check('an odd resolved type name (lower case) is refused, not treated as typeless',
  decide(load(true), tenantRequest('DELETE', 'DELETE', 'searchParameter'), tenantOnly, null), 'rejected');
check('an odd resolved type name (encoded) is refused',
  decide(load(true), tenantRequest('DELETE', 'DELETE', 'Search%50arameter'), tenantOnly, null), 'rejected');
check('a resolved type name with surrounding space is trimmed and allowed when listed',
  decide(load(true), tenantRequest('CREATE', 'POST', ' Patient '), tenantOnly, null), 'authorized');
check('the URL fallback skips empty segments (SBX-1//SearchParameter)',
  decide(load(true), requestDetails({ getTenantId: 'SBX-1', getRestOperationType: 'DELETE', getRequestType: 'DELETE', getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir/SBX-1//SearchParameter/x' }), tenantOnly, null),
  'rejected');
check('the URL fallback refuses an odd segment',
  decide(load(true), requestDetails({ getTenantId: 'SBX-1', getRestOperationType: 'DELETE', getRequestType: 'DELETE', getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir/SBX-1/searchparameter/x' }), tenantOnly, null),
  'rejected');
check('the URL fallback reads a partitionable type past empty segments',
  decide(load(true), requestDetails({ getTenantId: 'SBX-1', getRestOperationType: 'CREATE', getRequestType: 'POST', getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir//SBX-1//Patient' }), tenantOnly, null),
  'authorized');
check('the URL fallback treats a $ segment as no type (tenant-only principal allowed)',
  decide(load(true), requestDetails({ getTenantId: 'SBX-1', getRestOperationType: 'EXTENDED_OPERATION_SERVER', getOperation: '$delete-expunge', getRequestType: 'POST', getCompleteUrl: 'https://smile.sparked-fhir.com/aucore/fhir/SBX-1/$delete-expunge' }), tenantOnly, null),
  'authorized');
check('a typeless write to DEFAULT is still rejected by the DEFAULT rule',
  decide(load(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'TRANSACTION', getRequestType: 'POST' }), tenantAndDefault, null),
  'rejected');

const dflt = load(true);
decide(dflt, requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'DELETE', getRequestType: 'DELETE', getResourceName: 'SearchParameter' }), tenantAndDefault, null);
check('a non-partitionable write sent to DEFAULT itself logs one line, the existing one', dflt.logs.length, 1);
checkLog('and it is the existing DEFAULT line', dflt.logs, 'write to DEFAULT by sbx-client rejected', true);

const observedNp = load(false);
check('observe mode allows a non-partitionable tenant write',
  decide(observedNp, tenantRequest('DELETE', 'DELETE', 'SearchParameter'), tenantAndDefault, null), 'authorized');
checkLog('observe mode logs it as would be rejected', observedNp.logs, 'SearchParameter is not partitionable (request tenant SBX-1) WOULD BE REJECTED', true);

// The allowlist must track the aucore whitelist. A type whitelisted there and
// missing here would 403 every participant write of it on their own tenant; a
// conformance type wrongly listed here would reopen DEFAULT. All twelve of
// HAPI's non-partitionable names are subtracted, not only the ones aucore
// whitelists today, so whitelisting ValueSet later never makes this test ask
// for ValueSet on the allowlist.
// HAPI FHIR BaseRequestPartitionHelperSvc.NON_PARTITIONABLE_RESOURCE_NAMES
// (master, read 2026-11-30; docs/consent-service-rollout.md).
const HAPI_NON_PARTITIONABLE = [
  'SearchParameter', 'StructureDefinition', 'Questionnaire', 'CapabilityStatement',
  'CompartmentDefinition', 'OperationDefinition', 'Library', 'ConceptMap',
  'CodeSystem', 'ValueSet', 'NamingSystem', 'StructureMap',
];
check('HAPI\'s non-partitionable list has its twelve names', new Set(HAPI_NON_PARTITIONABLE).size, 12);
for (const type of HAPI_NON_PARTITIONABLE) {
  check(`${type} is never on PARTITIONABLE_TYPES`,
    Object.prototype.hasOwnProperty.call(load(true).context.PARTITIONABLE_TYPES, type), false);
}
const yaml = fs.readFileSync(path.join(__dirname, '..', 'smile', 'module-config', 'simplified-multinode.yaml'), 'utf8').split('\n');
const start = yaml.indexOf('  aucore:');
let end = yaml.length;
for (let i = start + 1; i < yaml.length; i++) {
  if (/^  [A-Za-z]/.test(yaml[i])) { end = i; break; }
}
const whitelists = yaml.slice(start, end)
  .map((line) => /^\s*resource_types\.supported\.whitelist:\s*"([^"]*)"/.exec(line))
  .filter(Boolean)
  .map((m) => m[1].split(',').map((t) => t.trim()).filter(Boolean));
check('aucore has exactly one resource type whitelist', start >= 0 && whitelists.length === 1, true);
const expected = (whitelists[0] || []).filter((t) => !HAPI_NON_PARTITIONABLE.includes(t)).sort();
const listed = Object.keys(load(true).context.PARTITIONABLE_TYPES).sort();
check('PARTITIONABLE_TYPES is the aucore whitelist minus HAPI\'s non-partitionable types',
  JSON.stringify(listed), JSON.stringify(expected));

// ---------------------------------------------------------------------------
// Observe mode
// ---------------------------------------------------------------------------

console.log('--- observe mode ---');

const observed = load(false);
check('observe mode allows a write that would be rejected',
  decide(observed, requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE', getRequestType: 'POST' }), participant, clientSession('platypus-demo')),
  'authorized');
checkLog('observe mode logs the would-be rejection', observed.logs, 'WOULD BE REJECTED', true);
checkLog('observe mode names the principal', observed.logs, 'platypus-demo-patient via platypus-demo', true);

const observedAllowed = load(false);
decide(observedAllowed, requestDetails({ getTenantId: 'FHIRFROG', getRestOperationType: 'CREATE', getRequestType: 'POST' }), participant, null);
checkLog('observe mode stays quiet for allowed writes', observedAllowed.logs, 'WOULD BE REJECTED', false);

// ---------------------------------------------------------------------------
// Logging cannot fail a request
// ---------------------------------------------------------------------------

console.log('--- logging is guarded ---');

/** Load the script into a sandbox with no Log global at all. */
function loadWithoutLog(enforce) {
  const context = {};
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: SCRIPT });
  vm.runInContext(`ENFORCE = ${enforce ? 'true' : 'false'};`, context);
  return { context, logs: [] };
}

check('a rejection still happens with no Log global',
  decide(loadWithoutLog(true), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE' }), participant, null),
  'rejected');

check('observe mode still allows with no Log global',
  decide(loadWithoutLog(false), requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE' }), participant, null),
  'authorized');

check('the fail-open path survives no Log global',
  decide(loadWithoutLog(true), requestDetails({ getRequestType: 'POST' }), participant, null),
  'authorized');

const brokenLog = (() => {
  const context = { Log: { info: () => { throw new Error('appender down'); },
                           warn: () => { throw new Error('appender down'); } } };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: SCRIPT });
  vm.runInContext('ENFORCE = true;', context);
  return { context, logs: [] };
})();
check('a Log implementation that throws does not fail the request',
  decide(brokenLog, requestDetails({ getTenantId: 'DEFAULT', getRestOperationType: 'CREATE' }), participant, null),
  'rejected');

// ---------------------------------------------------------------------------
// Shipping state
// ---------------------------------------------------------------------------

console.log('--- shipping state ---');

const pristine = vm.createContext({ Log: { info() {}, warn() {}, error() {} } });
vm.runInContext(SOURCE, pristine, { filename: SCRIPT });
check('the committed script ships enforcing',
  vm.runInContext('ENFORCE', pristine), true);

console.log(`\n${passes}/${passes + failures} checks passed`);
process.exit(failures > 0 ? 1 : 0);
