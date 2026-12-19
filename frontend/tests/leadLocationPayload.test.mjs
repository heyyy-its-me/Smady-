import test from 'node:test';
import assert from 'node:assert/strict';
import { buildLeadLocationPayload, hasUncommittedLocationQuery } from '../src/lib/leadLocationPayload.mjs';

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
