import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const workflow = require('../../n8n_workflows/Lead Management V2 with Google Maps (sanitized).json');
const nodeCode = (name) => workflow.nodes.find((node) => node.name === name).parameters.jsCode;
const execute = (name, input, lookup = () => input) => new Function(name === 'Parse ICP Payload' ? '$input' : '$', nodeCode(name))(
  name === 'Parse ICP Payload' ? { item: { json: input } } : (nodeName => ({ first: () => ({ json: lookup(nodeName) }) })),
);

const sample = {
  body: {
    request_id: 'request-test', user_id: 'user-test', customer_id: 'customer-test',
    callback_url: 'https://backend.test/callback', leadSource: 'linkedin',
    targetIndustries: ['Manufacturing'], industries: ['Automotive'],
    subIndustries: ['Industrial Automation'], roles: ['Founder'], companySize: '50-200', leadCount: 25,
    locationSelections: [
      { countryCode: 'AE', countryName: 'United Arab Emirates', cityName: 'Dubai' },
      { countryCode: 'AE', countryName: 'United Arab Emirates', cityName: 'Sharjah' },
      { countryCode: 'IN', countryName: 'India', cityName: 'Hyderabad' },
      { countryCode: 'CA', countryName: 'Canada', cityName: 'Toronto' },
    ],
    countries: ['United Arab Emirates', 'India', 'Canada'],
    cities: ['Dubai', 'Sharjah', 'Hyderabad', 'Toronto'],
  },
};

for (const node of workflow.nodes.filter((entry) => entry.type === 'n8n-nodes-base.code' && entry.parameters?.jsCode)) {
  assert.doesNotThrow(() => new Function(node.parameters.jsCode), `${node.name} should parse`);
}
assert.equal(workflow.active, false, 'checked-in workflow export must remain inactive');

test('parser preserves targeting metadata and routes city searches', () => {
  const parsed = execute('Parse ICP Payload', sample);
  assert.equal(parsed.target_industries, 'Manufacturing');
  assert.equal(parsed.sub_industries, 'Industrial Automation');
  assert.equal(parsed.has_priority_cities, true);
  assert.equal(parsed.lead_count, 25);
  assert.deepEqual(parsed.location_selections, sample.body.locationSelections);
  for (const key of ['request_id', 'user_id', 'customer_id', 'callback_url']) assert.equal(parsed[key], key === 'request_id' ? sample.body.request_id : sample.body[key]);

  const prepared = execute('Prepare Search Parameters', parsed);
  assert.equal(prepared.length, 3);
  assert.deepEqual(prepared.map((row) => [row.json.pipelineInput.personLocationCountryIncludes[0], row.json.pipelineInput.personLocationCityIncludes]), [
    ['United Arab Emirates', ['Dubai', 'Sharjah']], ['India', ['Hyderabad']], ['Canada', ['Toronto']],
  ]);
  assert(prepared.every((row) => row.json.has_priority_cities));
  assert(prepared.every((row) => row.json.pipelineInput.totalResults === 25));
  assert.deepEqual(prepared[0].json.pipelineInput.personTitleIncludes, ['Founder']);
  assert.deepEqual(prepared[0].json.pipelineInput.emailStatusIncludes, ['verified']);
  assert(Array.isArray(prepared[0].json.pipelineInput.companyIndustryIncludes));
  assert(Array.isArray(prepared[0].json.pipelineInput.companySizeIncludes));
});

test('country-only search selects the generic route and retains selected countries', () => {
  const payload = { body: { ...sample.body, cities: [], locationSelections: [] } };
  const parsed = execute('Parse ICP Payload', payload);
  assert.equal(parsed.has_priority_cities, false);
  const [prepared] = execute('Prepare Search Parameters', parsed);
  assert.equal(prepared.json.has_priority_cities, false);
  assert.deepEqual(prepared.json.codeCrafterInput.contact_location, ['united arab emirates', 'india', 'canada']);
  assert.equal('contact_city' in prepared.json.codeCrafterInput, false);
  assert.deepEqual(prepared.json.codeCrafterInput.contact_job_title, ['Founder']);
  assert.deepEqual(prepared.json.codeCrafterInput.email_status, ['validated']);
  assert.equal(prepared.json.codeCrafterInput.fetch_count, 25);
  assert(Array.isArray(prepared.json.codeCrafterInput.company_industry));
  assert(Array.isArray(prepared.json.codeCrafterInput.size));
});

test('Google Maps input uses country-qualified selected city searches and schema keys', () => {
  const payload = { ...sample, body: { ...sample.body, leadSource: 'google_maps' } };
  const parsed = execute('Parse ICP Payload', payload);
  const [prepared] = execute('Prepare Google Maps Params', parsed, (name) => name === 'Webhook' ? payload : parsed);
  const input = prepared.json.gmaps_input;
  assert.deepEqual(input.searchStringsArray, [
    'industrial automation companies in Dubai, United Arab Emirates',
    'industrial automation companies in Sharjah, United Arab Emirates',
    'industrial automation companies in Hyderabad, India',
    'industrial automation companies in Toronto, Canada',
  ]);
  assert.equal(input.maxCrawledPlacesPerSearch, 6);
  assert.equal('locationQuery' in input, false);
  for (const key of ['searchStringsArray', 'maxCrawledPlacesPerSearch', 'maximumLeadsEnrichmentRecords', 'language', 'proxyConfiguration']) {
    assert(key in input, `Google Maps actor input must contain ${key}`);
  }
  assert.equal(prepared.json.request_id, sample.body.request_id);
  assert.equal(prepared.json.user_id, sample.body.user_id);
});

test('outreach payload carries analysis context from the current webhook body', () => {
  const lead = { 'Lead ID': 'lead-1', 'Company Name': 'Acme', request_id: 'request-1' };
  const webhook = {
    body: {
      analysis: {
        product_name: 'Smady',
        company_name: 'Acme Labs',
        positioning: 'Sales operations automation',
        buyer_pain: 'Manual prospecting',
      },
      primary_icp: { icp: 'B2B SaaS companies' },
      buyer_persona: { pain_points: ['Slow lead research'], role: ['VP Sales'] },
      gtm_strategy: { target_countries: ['India', 'Canada'] },
    },
  };
  const buildPayload = workflow.nodes.find((node) => node.name === 'Build Outreach Payload');
  const result = new Function('$', buildPayload.parameters.jsCode)((name) => {
    if (name === 'Format Lead Data') return { item: { json: lead } };
    if (name === 'Webhook') return { first: () => ({ json: webhook }) };
    throw new Error(`Unexpected workflow node reference: ${name}`);
  });

  assert.equal(result.product_name, 'Smady');
  assert.equal(result.company_name, 'Acme Labs');
  assert.equal(result.positioning, 'Sales operations automation');
  assert.equal(result.target_market, 'B2B SaaS companies');
  assert.equal(result.pain_points, 'Slow lead research');
  assert.deepEqual(result.decision_makers, ['VP Sales']);
  assert.equal(result.target_locations, 'India, Canada');
});
