import test from 'node:test';
import assert from 'node:assert/strict';
import { buildLeadLocationPayload, hasUncommittedLocationQuery, resolveCityQueryCommit, resolveLocationCountries } from '../src/lib/leadLocationPayload.mjs';

const countries = [
  { name: 'United Arab Emirates', code: 'AE', geonameId: 290557 },
  { name: 'India', code: 'IN', geonameId: 1269750 },
  { name: 'Canada', code: 'CA', geonameId: 6251999 },
];
const makeCityOption = (country, cityName, id) => ({
  label: `${cityName} · ${country.name}`,
  key: String(id),
  country,
  city: { name: cityName, geonameId: id, countryCode: country.code },
});

test('typed but unselected city is blocked and not serialized', () => {
  assert.equal(hasUncommittedLocationQuery('Dubai'), true);
  assert.equal(hasUncommittedLocationQuery('   '), false);
  const options = [makeCityOption(countries[0], 'Dubai', 292223)];
  const payload = buildLeadLocationPayload({
    selectedCountries: ['United Arab Emirates'],
    selectedCountryRows: [countries[0]],
    selectedCities: [],
    cityOptions: options,
  });
  assert.deepEqual(JSON.parse(JSON.stringify(payload)).cities, []);
});

test('selected country chips remain in the submitted state and removing one removes its locations', () => {
  const indiaCity = makeCityOption(countries[1], 'Hyderabad', 1269843);
  const uaeCity = makeCityOption(countries[0], 'Dubai', 292223);
  const selectedPayload = buildLeadLocationPayload({
    selectedCountries: ['India', 'United Arab Emirates'],
    selectedCountryRows: [countries[1], countries[0]],
    selectedCities: [indiaCity.label, uaeCity.label],
    cityOptions: [indiaCity, uaeCity],
  });
  assert.deepEqual(selectedPayload.countries, ['India', 'United Arab Emirates']);
  assert.deepEqual(selectedPayload.cities, ['Hyderabad', 'Dubai']);

  const afterRemoval = buildLeadLocationPayload({
    selectedCountries: ['India'],
    selectedCountryRows: [countries[1]],
    selectedCities: [indiaCity.label],
    cityOptions: [indiaCity],
  });
  assert.deepEqual(afterRemoval.countries, ['India']);
  assert.deepEqual(afterRemoval.cities, ['Hyderabad']);
  assert.deepEqual(afterRemoval.locationSelections.map(({ countryCode }) => countryCode), ['IN']);
});

test('committed cities serialize in cities and retain country associations', () => {
  const options = [
    makeCityOption(countries[0], 'Dubai', 292223),
    makeCityOption(countries[1], 'Hyderabad', 1269843),
    makeCityOption(countries[2], 'Toronto', 6167865),
  ];
  const payload = buildLeadLocationPayload({
    selectedCountries: countries.map((row) => row.name),
    selectedCountryRows: countries,
    selectedCities: options.map((row) => row.label),
    cityOptions: options,
  });
  const serializedRequestBody = JSON.parse(JSON.stringify({ leadSource: 'linkedin', ...payload }));
  assert.deepEqual(serializedRequestBody.cities, ['Dubai', 'Hyderabad', 'Toronto']);
  assert.deepEqual(serializedRequestBody.locationSelections.map(({ countryName, cityName }) => [countryName, cityName]), [
    ['United Arab Emirates', 'Dubai'],
    ['India', 'Hyderabad'],
    ['Canada', 'Toronto'],
  ]);
});

test('country labels preserve the existing display-name contract when GeoNames labels differ', async () => {
  const fallback = countries.map((row) => ({ ...row }));
  const result = await resolveLocationCountries(async () => ({ countries: [
    { name: 'India Country Alias', code: 'IN', geonameId: 1269750 },
    { name: 'Canada', code: 'CA', geonameId: 6251999 },
  ] }), fallback.map(({ name }) => name), undefined, fallback);
  assert.equal(result.countries.find((row) => row.code === 'IN').name, 'India');
  assert.equal(result.countries.find((row) => row.code === 'IN').geonameId, 1269750);
  assert.ok(result.options.includes('United Arab Emirates'));
});

test('typed dataset city commits case-insensitively and duplicate selections are ignored', () => {
  const bengaluru = makeCityOption(countries[1], 'Bengaluru', 1277333);
  const hyderabad = makeCityOption(countries[1], 'Hyderabad', 1269843);
  assert.equal(resolveCityQueryCommit('  hyderabad  ', [bengaluru, hyderabad], [countries[1]]).option.label, hyderabad.label);
  assert.equal(resolveCityQueryCommit('Hyderabad', [bengaluru, hyderabad], [countries[1]], [hyderabad.label]).duplicate, true);
});

test('Enter and comma commitment allow a trimmed free-text city and serialize with selected suggestions', () => {
  const bengaluru = makeCityOption(countries[1], 'Bengaluru', 1277333);
  const typed = resolveCityQueryCommit('  Hyderabad  ', [bengaluru], [countries[1]]);
  const commaTyped = resolveCityQueryCommit(' Mysuru,', [bengaluru], [countries[1]]);
  assert.equal(typed.custom, true);
  assert.equal(typed.option.city.geonameId, undefined);
  assert.equal(typed.option.city.countryCode, 'IN');
  assert.equal(commaTyped.option.city.name, 'Mysuru');
  assert.equal(resolveCityQueryCommit('  ', [], [countries[1]]).ok, false);
  assert.equal(resolveCityQueryCommit('Unknown', [], countries).reason, 'choose-country');

  const options = [bengaluru, typed.option];
  const payload = buildLeadLocationPayload({
    selectedCountries: ['India'],
    selectedCountryRows: [countries[1]],
    selectedCities: options.map((row) => row.label),
    cityOptions: options,
  });
  for (const leadSource of ['linkedin', 'google_maps']) {
    const actualNetworkBody = JSON.parse(JSON.stringify({
      leadSource, companySize: '50-200', ...payload,
    }));
    assert.deepEqual(actualNetworkBody, {
      leadSource, companySize: '50-200', countries: ['India'], states: [],
      cities: ['Bengaluru', 'Hyderabad'],
      locationSelections: [
        { countryCode: 'IN', countryName: 'India', cityId: 1277333, cityName: 'Bengaluru' },
        { countryCode: 'IN', countryName: 'India', cityName: 'Hyderabad' },
      ],
    });
  }
});

test('custom city suggestions remain country-specific when several countries are selected', () => {
  const options = countries.slice(0, 2).map((country) => ({
    label: `Springfield · ${country.name}`,
    key: `custom:${country.code}:springfield`,
    country,
    city: { name: 'Springfield', countryCode: country.code },
    custom: true,
  }));
  assert.equal(resolveCityQueryCommit('Springfield', options, countries.slice(0, 2)).reason, 'ambiguous');
  const selected = options[1];
  const payload = buildLeadLocationPayload({
    selectedCountries: countries.slice(0, 2).map((row) => row.name),
    selectedCountryRows: countries.slice(0, 2),
    selectedCities: [selected.label],
    cityOptions: options,
  });
  assert.deepEqual(payload.locationSelections.find((row) => row.cityName), {
    countryCode: selected.country.code, countryName: selected.country.name, cityName: 'Springfield',
  });
});

test("typed cities reach the payload without picking suggestions", async () => {
  const { buildTypedLocationPayload } = await import("../src/lib/leadLocationPayload.mjs");
  assert.deepEqual(buildTypedLocationPayload(["Cote d'Ivoire", "India"], " Abidjan, ,New Delhi "), {
    countries: ["Cote d'Ivoire", "India"],
    cities: ["Abidjan", "New Delhi"],
    states: [],
    locationSelections: [],
  });
  assert.deepEqual(buildTypedLocationPayload([], " ").cities, []);
});
