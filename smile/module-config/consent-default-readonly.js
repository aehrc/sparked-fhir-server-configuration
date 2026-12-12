/**
 * Consent service: read-only DEFAULT partition.
 *
 * Enforces ADR 0001 (points 2, 3, 6): every session, anonymous and
 * authenticated, may READ the shared `DEFAULT` partition, but no participant
 * session may WRITE it. Smile CDR's `FHIR_ACCESS_PARTITION_NAME` gates read and
 * write together and there is no partition-scoped read-only permission, so
 * tenant principals are granted `<TENANT>,DEFAULT` for the authenticated
 * `DEFAULT` read and this consent service supplies the missing half: it rejects
 * writes whose resolved request partition is `DEFAULT`.
 *
 * A request's partition is not always where its write lands. HAPI FHIR stores
 * the non-partitionable types (SearchParameter, StructureDefinition,
 * Questionnaire, StructureMap and the other conformance and terminology types)
 * only in `DEFAULT`, whatever tenant the URL names, so a DELETE of
 * `SearchParameter/x` posted to `/fhir/SBX-1/` is a write to `DEFAULT`. A
 * non-curator write of any type that is not on PARTITIONABLE_TYPES is therefore
 * treated as a write to `DEFAULT` too, including the write entries inside a
 * transaction or batch bundle. See ADR 0001, "Non-partitionable types".
 *
 * Read versus write is decided from the REST operation type, then, for an
 * extended operation, from the operation name against an allowlist, and only
 * then from the HTTP verb. The verb alone is not enough: `$validate` and
 * `$expunge` are both POSTs and only one of them writes.
 *
 * Config keys, on the FHIR REST Endpoint module (NOT persistence):
 *   consent_service.enabled:     true
 *   consent_service.script.file: classpath:config_seeding/consent-default-readonly.js
 *
 * Mounted on the endpoint rather than on storage deliberately. Package registry
 * seeding, IG installs and every other internal DAO write into DEFAULT happen
 * below the REST layer, so an endpoint mount cannot stop the node coming up. A
 * storage mount would put this script in the path of startup seeding, where a
 * rejection or a script error means the node never becomes healthy. Participant
 * traffic is all REST, so the endpoint mount loses no coverage that matters.
 *
 * Docs: https://smilecdr.com/docs/security/consent_service_javascript.html
 *
 * ENFORCING. `ENFORCE` is true: writes to DEFAULT from non-curator principals
 * are rejected with a bare 403 and logged. It shipped in observe mode first and
 * ran that way on live aucore from 2026-08-19, which is how the accessor probing
 * and the curator exemption were verified against the deployed build. Set
 * ENFORCE back to false to return to logging without blocking, or
 * consent_service.enabled to false to take the script out of the request path
 * entirely. See docs/consent-service-rollout.md.
 */

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

/** false: log decisions, reject nothing. true: enforce. */
var ENFORCE = true;

/** Partition whose writes are protected. Reads are never blocked. */
var PROTECTED_PARTITION = 'DEFAULT';

/** Prefix on every log line from this script, so the rollout is greppable. */
var TAG = '[consent-default-readonly]';

/**
 * Authorities that identify a principal allowed to write DEFAULT.
 *
 * FHIR_ACCESS_PARTITION_ALL is the load-bearing one, and the reason this list is
 * not just the superuser roles: participants are provisioned with
 * FHIR_ACCESS_PARTITION_NAME:<TENANT>, while curator and admin principals get
 * partition-wide access. That makes it the discriminator that actually tracks
 * how accounts are provisioned in this repo, rather than one that happens to
 * match today's admin account.
 */
var CURATOR_AUTHORITIES = [
  'ROLE_SUPERUSER',
  'ROLE_FHIR_CLIENT_SUPERUSER',
  'FHIR_ACCESS_PARTITION_ALL',
];

/**
 * Resource types that aucore stores in the request's own partition.
 *
 * Every other type is treated as non-partitionable: a non-curator write of it
 * is a write to DEFAULT whatever the request tenant, because that is where
 * HAPI FHIR puts it (BaseRequestPartitionHelperSvc.NON_PARTITIONABLE_RESOURCE_NAMES,
 * measured on aucore on 2026-11-30: a tenant DELETE of SearchParameter,
 * StructureDefinition or Questionnaire is authorised against DEFAULT).
 *
 * This is an ALLOWLIST so that it fails closed. A type that is missing from it
 * costs participants a 403 on their own tenant for that type, which is loud and
 * shows up in the log line below; a type wrongly on it would let participants
 * edit DEFAULT. It is the `resource_types.supported.whitelist` of the aucore
 * persistence module (module-config/simplified-multinode.yaml) minus the
 * non-partitionable types on that list (StructureDefinition, SearchParameter,
 * Questionnaire, StructureMap), and scripts/test_consent_default_readonly.js
 * fails when the two drift apart. Whitelisting a new partitionable type on
 * aucore means adding it here in the same change.
 */
var PARTITIONABLE_TYPES = {
  AllergyIntolerance: true,
  Bundle: true,
  CarePlan: true,
  CareTeam: true,
  CommunicationRequest: true,
  Composition: true,
  Condition: true,
  Consent: true,
  Coverage: true,
  Device: true,
  DiagnosticReport: true,
  DocumentReference: true,
  Encounter: true,
  Endpoint: true,
  Goal: true,
  HealthcareService: true,
  Immunization: true,
  Location: true,
  Medication: true,
  MedicationDispense: true,
  MedicationRequest: true,
  MedicationStatement: true,
  Observation: true,
  Organization: true,
  Patient: true,
  Practitioner: true,
  PractitionerRole: true,
  Procedure: true,
  Provenance: true,
  QuestionnaireResponse: true,
  RelatedPerson: true,
  ServiceRequest: true,
  Specimen: true,
  Task: true,
};

/** REST operation types whose body is a Bundle of entries, each its own request. */
var BUNDLE_OPERATIONS = { TRANSACTION: true, BATCH: true };

/** Bundle entry methods that write. GET and HEAD entries are reads. */
var WRITE_ENTRY_METHODS = { POST: true, PUT: true, PATCH: true, DELETE: true };

/**
 * HTTP verbs that can never modify state. Everything else is treated as a write
 * unless the REST operation type says otherwise.
 */
var READ_VERBS = { GET: true, HEAD: true, OPTIONS: true };

/**
 * REST operation types that are reads despite arriving as POST. A FHIR search
 * can be POSTed to `[type]/_search`, and blocking that would break exactly the
 * authenticated DEFAULT read this change exists to enable.
 *
 * VALIDATE is here for the same reason. HAPI gives `$validate` its own
 * operation type rather than folding it in with the extended operations, so on
 * a build that reports it that way a POST of `[type]/$validate` never reaches
 * the operation-name allowlist below and has to be recognised here. `$validate`
 * runs the validator over a body the caller supplied and returns an
 * OperationOutcome; it persists nothing, whatever its mode parameter says.
 */
var READ_OPERATIONS = {
  READ: true,
  VREAD: true,
  VLREAD: true,
  SEARCH_TYPE: true,
  SEARCH_SYSTEM: true,
  HISTORY_INSTANCE: true,
  HISTORY_TYPE: true,
  HISTORY_SYSTEM: true,
  GET_PAGE: true,
  METADATA: true,
  VALIDATE: true,
};

/** REST operation types that modify state. */
var WRITE_OPERATIONS = {
  CREATE: true,
  UPDATE: true,
  PATCH: true,
  DELETE: true,
  // A transaction or batch can carry write entries, so gate the whole bundle.
  TRANSACTION: true,
  BATCH: true,
  // HAPI gives the metadata-editing operations their own types, the way it does
  // VALIDATE. Naming them here means a build that reports the type never
  // depends on the operation name to catch them, and `$meta` being an allowed
  // read cannot be mistaken for its two writing siblings.
  META_ADD: true,
  META_DELETE: true,
};

/**
 * Extended operations that cannot modify state, keyed by operation name.
 *
 * An extended operation is a read or a write depending on which operation it
 * is, and nothing else: `$expand` and `$expunge` arrive over the same verb, at
 * the same operation type, and differ only by name. The verb cannot separate
 * them, which is why this list exists.
 *
 * This is an ALLOWLIST and not a denylist, and the distinction is the whole
 * point. An operation that is not on it is treated as a write. Smile CDR and
 * HAPI ship operations this node does not serve today, an IG install can add
 * more, and a later release can add one that writes; naming the writers instead
 * would mean every operation nobody thought of defaults to allowed, which is
 * how a curated partition ends up edited by something that was never reviewed.
 * Adding an entry here is therefore a deliberate decision that the operation's
 * whole contract is to compute an answer out of data that is already stored.
 *
 * On the list: `$validate` runs the validator; `$expand`, `$lookup`,
 * `$validate-code`, `$translate` and `$subsumes` answer terminology questions;
 * `$everything`, `$summary`, `$docref`, `$diff`, `$last-n`, `$stats` and
 * `$binary-access-read` gather, compare or count resources that are already
 * there; `$meta` reads tags and security labels; `$graphql` is query-only,
 * HAPI implementing no mutation half of GraphQL.
 *
 * Deliberately off it, each because it writes: `$expunge`, `$reindex`,
 * `$mark-all-resources-for-reindexing` and `$perform-reindexing-pass` destroy
 * or rewrite storage; `$meta-add` and `$meta-delete` edit resource metadata;
 * `$apply-codesystem-delta-add` and `$apply-codesystem-delta-remove` edit a
 * CodeSystem in place; the `$partition-management-*` family edits the partition
 * map this script is protecting; `$import` loads data, `$export` writes a bulk
 * job, and `$process-message` and `$submit-data` hand a payload to something
 * that stores it.
 */
var READ_OPERATION_NAMES = {
  '$validate': true,
  '$expand': true,
  '$lookup': true,
  '$validate-code': true,
  '$translate': true,
  '$subsumes': true,
  '$everything': true,
  '$summary': true,
  '$docref': true,
  '$meta': true,
  '$graphql': true,
  '$diff': true,
  '$last-n': true,
  '$stats': true,
  '$binary-access-read': true,
};

// ---------------------------------------------------------------------------
// Accessor probing
//
// theRequestDetails is a RequestDetailsJson. Smile CDR documents the callback
// signatures but not this object's accessors, and they have moved between
// releases. Every read below is therefore attempted and allowed to fail, and
// what resolved is logged in observe mode. Nothing here may throw: an exception
// out of consentStartOperation fails the request, and this script sits in front
// of every REST call on the node.
// ---------------------------------------------------------------------------

/**
 * Log without ever being able to fail a request.
 *
 * Log is provided by Smile CDR's JavaScript environment and smart-post-authorize.js
 * relies on it, but this script runs in front of every REST call on the module,
 * and the whole design is that nothing in it can take the endpoint down. An
 * unguarded Log call inside a catch block would do exactly that if the global
 * were ever absent or renamed.
 */
function logLine(theLevel, theMessage) {
  try {
    if (typeof Log === 'undefined' || !Log) {
      return;
    }
    if (typeof Log[theLevel] === 'function') {
      Log[theLevel](theMessage);
    }
  } catch (e) {
    // Nothing useful left to do: logging is the thing that failed.
  }
}

/** Call a no-arg accessor by name, returning null rather than throwing. */
function tryAccessor(theObject, theName) {
  try {
    if (!theObject || typeof theObject[theName] !== 'function') {
      return null;
    }
    var value = theObject[theName]();
    if (value === null || value === undefined) {
      return null;
    }
    value = '' + value;
    return value.length > 0 ? value : null;
  } catch (e) {
    return null;
  }
}

/**
 * The partition the request targets, or null if it cannot be determined.
 *
 * Tries the direct accessors first, then falls back to the tenant segment of
 * the URL, which is where URL-based multitenancy puts it
 * (https://host/aucore/fhir/<PARTITION>/...).
 */
function resolvePartition(theRequestDetails) {
  var direct = tryAccessor(theRequestDetails, 'getTenantId')
    || tryAccessor(theRequestDetails, 'getPartitionName');
  if (direct) {
    return direct;
  }

  var url = tryAccessor(theRequestDetails, 'getFhirServerBase')
    || tryAccessor(theRequestDetails, 'getCompleteUrl')
    || tryAccessor(theRequestDetails, 'getRequestPath');
  if (!url) {
    return null;
  }

  // Take the segment after "/fhir/". Strip any query string first.
  var path = ('' + url).split('?')[0];
  var marker = path.indexOf('/fhir/');
  if (marker < 0) {
    return null;
  }
  var rest = path.substring(marker + '/fhir/'.length);
  var segment = rest.split('/')[0];
  return segment && segment.length > 0 ? segment : null;
}

/**
 * Fold an operation type into the spelling READ_OPERATIONS is keyed by.
 *
 * The build running today reports the enum constant (`SEARCH_TYPE`), which is
 * how the POSTed-search exemption works at all, but the same value has a wire
 * code spelling (`search-type`) and this object is not documented. Uppercasing
 * and turning hyphens into underscores accepts either, and costs nothing if
 * only one ever arrives.
 */
function normaliseOperationType(theValue) {
  return ('' + theValue).toUpperCase().replace(/-/g, '_');
}

/**
 * The extended operation's name, as a single leading `$` and lower case, or
 * null if it cannot be read.
 *
 * `getOperation` is the usual accessor; the other two are tried for the same
 * reason resolvePartition tries three, which is that RequestDetailsJson is
 * undocumented and its accessors have moved between releases. The `$` is
 * stripped and put back rather than matched, because a build may report the
 * name with it or without it, and the leading `$` on every key also means a
 * name can never collide with something inherited from Object.prototype.
 */
function resolveOperationName(theRequestDetails) {
  var name = tryAccessor(theRequestDetails, 'getOperation')
    || tryAccessor(theRequestDetails, 'getOperationType')
    || tryAccessor(theRequestDetails, 'getExtendedOperationName');
  if (!name) {
    return null;
  }

  var trimmed = ('' + name).toLowerCase().replace(/^\s+/, '').replace(/\s+$/, '');
  while (trimmed.length > 0 && trimmed.charAt(0) === '$') {
    trimmed = trimmed.substring(1);
  }
  return trimmed.length > 0 ? '$' + trimmed : null;
}

/**
 * True if this request modifies state.
 *
 * The REST operation type is authoritative when it resolves to one of the two
 * tables. An extended operation resolves to neither, so the operation name
 * decides, and the HTTP verb is the last resort: deliberately conservative,
 * with an unrecognised verb counting as a write.
 *
 * The name check runs after WRITE_OPERATIONS on purpose. A request whose
 * operation type already says CREATE stays a write whatever name comes back
 * with it, so the allowlist can only ever exempt a request the operation type
 * left undecided; it can never overturn a write the type identified.
 */
function isWrite(theRequestDetails) {
  var op = tryAccessor(theRequestDetails, 'getRestOperationType');
  if (op) {
    var normalised = normaliseOperationType(op);
    if (READ_OPERATIONS[normalised] === true) {
      return false;
    }
    if (WRITE_OPERATIONS[normalised] === true) {
      return true;
    }
    // An extended operation ($everything, $validate, $expunge, ...). Which one
    // it is decides, so fall through to the name.
  }

  var operation = resolveOperationName(theRequestDetails);
  if (operation && READ_OPERATION_NAMES[operation] === true) {
    return false;
  }

  var verb = tryAccessor(theRequestDetails, 'getRequestType')
    || tryAccessor(theRequestDetails, 'getHttpMethod');
  if (verb && READ_VERBS[verb.toUpperCase()] === true) {
    return false;
  }
  return true;
}

/** True if this principal is allowed to write the protected partition. */
function isCurator(theUserSession) {
  if (!theUserSession || typeof theUserSession.hasAuthority !== 'function') {
    return false;
  }
  for (var i = 0; i < CURATOR_AUTHORITIES.length; i++) {
    try {
      if (theUserSession.hasAuthority(CURATOR_AUTHORITIES[i])) {
        return true;
      }
    } catch (e) {
      // Accessor shape differs on this build; treat as not a curator and keep
      // checking the remaining authorities.
    }
  }
  return false;
}

/** Short principal description for the log line. Never throws. */
function describePrincipal(theUserSession, theClientSession) {
  var user = tryAccessor(theUserSession, 'getUsername')
    || tryAccessor(theUserSession, 'getUserId');
  var client = tryAccessor(theClientSession, 'getClientId')
    || tryAccessor(theClientSession, 'getClientName');
  if (user && client) {
    return user + ' via ' + client;
  }
  return user || client || 'anonymous';
}

// ---------------------------------------------------------------------------
// Non-partitionable types
//
// Everything below reads Java objects that GraalJS hands over (smart-post-
// authorize.js found on aucore that a host Set or List may answer to none of
// its own methods, #132 and #134), so each read tries several shapes, each on
// its own, and none of them may throw.
// ---------------------------------------------------------------------------

/** Read a member by property, then by getter. Null when neither answers. */
function readMember(theObject, theProperty, theGetter) {
  if (theObject === null || theObject === undefined) {
    return null;
  }
  try {
    var value = theObject[theProperty];
    if (value !== null && value !== undefined && typeof value !== 'function') {
      return value;
    }
  } catch (e) {
    // Fall through to the getter.
  }
  try {
    if (typeof theObject[theGetter] === 'function') {
      var got = theObject[theGetter]();
      if (got !== null && got !== undefined) {
        return got;
      }
    }
  } catch (e) {
    // Neither shape answers on this build.
  }
  return null;
}

/** A member as a trimmed string, or null. */
function readString(theObject, theProperty, theGetter) {
  var value = readMember(theObject, theProperty, theGetter);
  if (value === null) {
    return null;
  }
  try {
    var text = ('' + value).replace(/^\s+/, '').replace(/\s+$/, '');
    return text.length > 0 ? text : null;
  } catch (e) {
    return null;
  }
}

/**
 * The items of a JS array or a Java List or Iterable, as a JS array, or null
 * when the value answers in none of those shapes. A string never counts.
 */
function listItems(theList) {
  if (theList === null || theList === undefined || typeof theList === 'string') {
    return null;
  }
  if (Array.isArray(theList)) {
    return theList;
  }
  var out;
  try {
    if (typeof theList.size === 'function' && typeof theList.get === 'function') {
      var size = Number(theList.size());
      if (!isNaN(size)) {
        out = [];
        for (var i = 0; i < size; i++) {
          out.push(theList.get(i));
        }
        return out;
      }
    }
  } catch (e) {
    // Try the next shape.
  }
  try {
    if (typeof theList === 'object') {
      out = [];
      for (var item of theList) {
        out.push(item);
      }
      return out;
    }
  } catch (e) {
    // Not iterable here either.
  }
  try {
    if (typeof theList.length === 'number') {
      out = [];
      for (var j = 0; j < theList.length; j++) {
        out.push(theList[j]);
      }
      return out;
    }
  } catch (e) {
    // Out of shapes.
  }
  return null;
}

/** A value fit for one log line: no control characters, at most 80 characters. */
function clean(theValue) {
  return ('' + theValue).replace(/[\x00-\x1f\x7f]/g, '?').substring(0, 80);
}

/** True if a type name looks like a FHIR resource type rather than `$op` or `_search`. */
function isTypeName(theValue) {
  return typeof theValue === 'string' && /^[A-Z][A-Za-z]{0,63}$/.test(theValue);
}

/** True if a non-curator write of this type lands in DEFAULT. */
function isNonPartitionable(theType) {
  return PARTITIONABLE_TYPES[theType] !== true;
}

/**
 * The resource type a typed request targets, or null for a request at the
 * server base (a transaction, a batch, a system operation).
 *
 * `resourceName` is documented on RequestDetailsJson. The URL is the fallback,
 * taking the segment after the tenant (`/fhir/<TENANT>/<Type>/...`); empty
 * segments are skipped, because Smile answers `DEFAULT//Patient` as
 * `DEFAULT/Patient`. A name is returned as read, not checked for its shape:
 * the caller refuses anything that is not on PARTITIONABLE_TYPES, so an odd
 * name fails closed. Only a missing segment or one starting with `$` (a
 * system operation) counts as no type.
 */
function resolveResourceName(theRequestDetails) {
  var name = tryAccessor(theRequestDetails, 'getResourceName')
    || readString(theRequestDetails, 'resourceName', 'getResourceName');
  if (name) {
    name = ('' + name).replace(/^\s+/, '').replace(/\s+$/, '');
    if (name.length > 0) {
      return name;
    }
  }
  var url = tryAccessor(theRequestDetails, 'getCompleteUrl');
  if (!url) {
    return null;
  }
  var path = url.split('?')[0];
  var marker = path.indexOf('/fhir/');
  if (marker < 0) {
    return null;
  }
  var segments = path.substring(marker + '/fhir/'.length).split('/')
    .filter(function (theSegment) { return theSegment.length > 0; });
  var segment = segments[1];
  if (!segment || segment.charAt(0) === '$') {
    return null;
  }
  return segment;
}

/** The resource type a bundle entry's request URL names, or null. */
function entryUrlType(theUrl) {
  if (!theUrl) {
    return null;
  }
  var path = ('' + theUrl).split('?')[0];
  var marker = path.indexOf('/fhir/');
  if (marker >= 0) {
    // An absolute URL: skip the tenant segment.
    var parts = path.substring(marker + '/fhir/'.length).split('/');
    return isTypeName(parts[1]) ? parts[1] : null;
  }
  var first = path.replace(/^\/+/, '').split('/')[0];
  return isTypeName(first) ? first : null;
}

/** The resourceType of an entry's resource, from a FHIR JSON object or a HAPI model object. */
function entryResourceType(theResource) {
  if (theResource === null || theResource === undefined) {
    return null;
  }
  var type = readString(theResource, 'resourceType', 'fhirType');
  if (type && type.indexOf('.') >= 0) {
    // A Java enum's string form can carry its class name.
    type = type.substring(type.lastIndexOf('.') + 1);
  }
  return isTypeName(type) ? type : null;
}

/**
 * The request body of a transaction or batch, as a JS array of entries, or
 * null when this build does not hand the body to the script.
 *
 * RequestDetailsJson documents no body member, so this is a probe: a FHIR JSON
 * string, a parsed JSON object, or a HAPI Bundle, under `resource` or
 * `getResource()`. When none answers the caller decides from the principal.
 */
function readBundleEntries(theRequestDetails) {
  var body = readMember(theRequestDetails, 'resource', 'getResource');
  if (body === null) {
    return null;
  }
  try {
    if (typeof body === 'string') {
      body = JSON.parse(body);
    }
  } catch (e) {
    return null;
  }
  return listItems(readMember(body, 'entry', 'getEntry'));
}

/**
 * The first write entry of a bundle whose target is non-partitionable, as
 * `{ method, type }`, or null when every write entry stays in the request's
 * partition. An entry whose type cannot be read counts as non-partitionable,
 * so an unreadable entry fails closed.
 */
function nonPartitionableEntry(theEntries) {
  for (var i = 0; i < theEntries.length; i++) {
    var entry = theEntries[i];
    var request = readMember(entry, 'request', 'getRequest');
    var method = readString(request, 'method', 'getMethod');
    method = method ? method.substring(method.lastIndexOf('.') + 1).toUpperCase() : null;
    if (method !== null && WRITE_ENTRY_METHODS[method] !== true) {
      continue;
    }
    var urlType = entryUrlType(readString(request, 'url', 'getUrl'));
    var resourceType = entryResourceType(readMember(entry, 'resource', 'getResource'));
    if (urlType === null && resourceType === null) {
      return { method: method || 'unknown', type: 'unknown' };
    }
    if (urlType !== null && isNonPartitionable(urlType)) {
      return { method: method || 'unknown', type: urlType };
    }
    if (resourceType !== null && isNonPartitionable(resourceType)) {
      return { method: method || 'unknown', type: resourceType };
    }
  }
  return null;
}

/**
 * Whether the principal holds DEFAULT as a partition grant of its own: true,
 * false, or null when the authorities cannot be read on this build.
 *
 * Read from UserSessionDetails `authorities` (GrantedAuthority: `permission`
 * and `argument`). Only a FHIR_ACCESS_PARTITION_NAME whose whole argument is
 * `DEFAULT` counts. Measured on Smile CDR 2026.05.R01 (aucore's version, local
 * container, 2026-11-30): a principal holding `DEFAULT` inside a list
 * (`SBX-1,DEFAULT`, `DEFAULT,SBX-1`, `SBX-1, DEFAULT`) reads and writes
 * DEFAULT's partitionable types but is refused every non-partitionable type,
 * even a GET of DEFAULT/SearchParameter, by Smile's own partition check; a
 * principal holding `SBX-1` and `DEFAULT` as two authorities, or `DEFAULT`
 * alone, is not refused, and with the script before this change deleted a
 * DEFAULT SearchParameter through the SBX-1 base, directly and as a
 * transaction entry. Live aucore agreed on 2026-11-30 for
 * `platypus-demo-patient` (`PLATYPUS,DEFAULT`): GET of DEFAULT's and
 * PLATYPUS's SearchParameter and Questionnaire, and of DEFAULT's
 * StructureDefinition, answered 403, and GET DEFAULT/Patient 200.
 *
 * An argument that will not read counts as DEFAULT. A list whose items exist
 * but whose permission will not read on one of them gives null, not false:
 * that item could be the DEFAULT grant. (UserSessionDetails documents only
 * `hasAuthority(thePermission)`, which cannot ask about an argument.)
 */
function holdsDefault(theUserSession) {
  if (!theUserSession) {
    return null;
  }
  var authorities = listItems(readMember(theUserSession, 'authorities', 'getAuthorities'));
  if (authorities === null) {
    return null;
  }
  var unreadable = false;
  for (var i = 0; i < authorities.length; i++) {
    var permission = readString(authorities[i], 'permission', 'getPermission');
    if (permission === null) {
      unreadable = true;
      continue;
    }
    if (permission !== 'FHIR_ACCESS_PARTITION_NAME') {
      continue;
    }
    var argument = readString(authorities[i], 'argument', 'getArgument');
    if (argument === null || argument === PROTECTED_PARTITION) {
      return true;
    }
  }
  return unreadable ? null : false;
}

/**
 * Why a non-curator write sent to a partition other than DEFAULT lands in
 * DEFAULT, as a phrase for the log line, or null when it stays in the
 * request's partition.
 *
 * A typed request is decided by its type: anything not on PARTITIONABLE_TYPES
 * is refused. A transaction or batch is decided by its write entries when the
 * script can read them. Smile CDR 2026.05.R01 does not hand the body to the
 * script (measured locally on 2026-11-30: no `resource` or `getResource` on
 * RequestDetailsJson for a transaction or a batch), so in practice the
 * principal decides, and it decides a typeless write the same way (a system
 * operation such as `$delete-expunge` posted to the tenant base, whose target
 * the script cannot see either). A principal holding DEFAULT as a grant of its
 * own (see holdsDefault) has those requests refused, because then nothing else
 * stops one reaching a non-partitionable type. Any other principal's are
 * allowed, because Smile's own partition check refuses it the
 * non-partitionable types (measured on aucore on 2026-11-30 for a tenant-only
 * grant and for a `<TENANT>,DEFAULT` list, and locally). The sandbox reset
 * depends on that: its tenant-only ops clients post a typeless
 * `$delete-expunge` to their tenant base. A principal whose authorities will
 * not read is allowed with a warning, the same fail-open the unresolved
 * partition takes.
 *
 * The allowance is logged at debug, not info: Platypus, the sandbox seeds and
 * the sandbox resets post these all day, and the warning is what the live
 * check looks for.
 */
function nonPartitionableReason(theRequestDetails, theUserSession, thePartition, thePrincipal) {
  var op = tryAccessor(theRequestDetails, 'getRestOperationType');
  var normalised = op ? normaliseOperationType(op) : null;
  var tenant = clean(thePartition === null ? 'unresolved' : thePartition);
  var kind;

  if (normalised !== null && BUNDLE_OPERATIONS[normalised] === true) {
    kind = normalised.toLowerCase();
    var entries = readBundleEntries(theRequestDetails);
    if (entries !== null) {
      var hit = nonPartitionableEntry(entries);
      return hit === null ? null
        : kind + ' entry ' + clean(hit.method) + ' ' + clean(hit.type)
          + ' is not partitionable (request tenant ' + tenant + ')';
    }
    kind = kind + ' entries could not be read';
  } else {
    var type = resolveResourceName(theRequestDetails);
    if (type !== null) {
      return isNonPartitionable(type)
        ? clean(type) + ' is not partitionable (request tenant ' + tenant + ')'
        : null;
    }
    var operation = resolveOperationName(theRequestDetails);
    kind = 'request with no resource type ('
      + clean(operation || normalised || 'unknown operation') + ')';
  }

  var reach = holdsDefault(theUserSession);
  if (reach === true) {
    return kind + ' and the principal holds a ' + PROTECTED_PARTITION
      + ' grant of its own (request tenant ' + tenant + ')';
  }
  if (reach === false) {
    logLine('debug', TAG + ' ' + kind + ' by ' + thePrincipal + ' on ' + tenant
      + ': allowed, the principal holds no ' + PROTECTED_PARTITION + ' grant of its own');
    return null;
  }
  logLine('warn', TAG + ' ' + kind + ' by ' + thePrincipal + ' on ' + tenant
    + ': the principal\'s partitions could not be read either, allowing request. '
    + 'Non-partitionable types are not protected from it on this build.');
  return null;
}

// ---------------------------------------------------------------------------
// Callbacks
// ---------------------------------------------------------------------------

/**
 * Runs once at the start of every operation.
 *
 * Every path ends in authorized() or reject(), never proceed(). authorized()
 * short-circuits the per-resource consent callbacks, which the Smile CDR docs
 * call out as a significant performance cost; this node serves bulk reads of
 * the curated dataset, so skipping them matters. That is also why
 * consentCanSeeResource and consentWillSeeResource are not defined here: all
 * five callbacks are optional, and they would be unreachable.
 */
function consentStartOperation(theRequestDetails, theUserSession, theContextServices, theClientSession) {
  var partition;
  var write;
  var curator;

  try {
    partition = resolvePartition(theRequestDetails);
    write = isWrite(theRequestDetails);
    curator = isCurator(theUserSession);
  } catch (e) {
    // Defensive: nothing above should throw, but a script error here would
    // otherwise take out every request on the node.
    logLine('warn', TAG + ' evaluation failed, allowing request: ' + e);
    theContextServices.authorized();
    return;
  }

  // A write that the request names a tenant for can still land in DEFAULT:
  // see PARTITIONABLE_TYPES. Decided before the unresolved-partition fail-open,
  // because the type alone settles where these writes go.
  if (write && !curator && partition !== PROTECTED_PARTITION) {
    var reason = null;
    var principal = describePrincipal(theUserSession, theClientSession);
    try {
      reason = nonPartitionableReason(theRequestDetails, theUserSession, partition, principal);
    } catch (e) {
      logLine('warn', TAG + ' non-partitionable check failed, continuing: ' + e);
      reason = null;
    }
    if (reason !== null) {
      var nonPartitionable = TAG + ' write to ' + PROTECTED_PARTITION + ' by '
        + principal + ': ' + reason;
      if (!ENFORCE) {
        logLine('info', nonPartitionable + ' WOULD BE REJECTED (observe mode)');
        theContextServices.authorized();
        return;
      }
      logLine('info', nonPartitionable + ', rejected');
      theContextServices.reject();
      return;
    }
  }

  if (partition === null) {
    // Fail open, loudly. The accessors did not resolve on this build. Failing
    // closed would reject every write on every tenant, including the curated
    // data loaders; failing open restores exactly the behaviour that existed
    // before this script, which is a state we already live with.
    logLine('warn', TAG + ' could not resolve the request partition, allowing '
      + 'request. This script is not protecting anything until that is fixed.');
    theContextServices.authorized();
    return;
  }

  if (partition !== PROTECTED_PARTITION || !write || curator) {
    theContextServices.authorized();
    return;
  }

  var summary = TAG + ' write to ' + PROTECTED_PARTITION + ' by '
    + describePrincipal(theUserSession, theClientSession);

  if (!ENFORCE) {
    logLine('info', summary + ' WOULD BE REJECTED (observe mode)');
    theContextServices.authorized();
    return;
  }

  // reject() takes no message, so the reason only exists in the log. A
  // participant sees a bare 403; docs/consent-service-rollout.md records that.
  logLine('info', summary + ' rejected');
  theContextServices.reject();
}
