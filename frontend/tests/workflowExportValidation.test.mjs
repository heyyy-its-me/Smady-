import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const workflowFiles = [
  'Lead Management V2 with Google Maps (sanitized).json',
  'Outreach Agent - User Google OAuth - Phase 1.json',
];

for (const file of workflowFiles) {
  const workflow = JSON.parse(await readFile(new URL(`../../n8n_workflows/${file}`, import.meta.url), 'utf8'));
  const nodeNames = new Set(workflow.nodes.map((node) => node.name));

  test(`${file} has valid node connections, expressions, and code`, () => {
    assert.equal(workflow.active, false, 'checked-in workflows must remain inactive');

    for (const [source, outputs] of Object.entries(workflow.connections || {})) {
      assert(nodeNames.has(source), `connection source ${source} does not exist`);
      for (const lanes of Object.values(outputs)) {
        for (const lane of lanes) {
          for (const edge of lane) assert(nodeNames.has(edge.node), `connection target ${edge.node} does not exist`);
        }
      }
    }

    for (const node of workflow.nodes) {
      const parameters = JSON.stringify(node.parameters || {});
      const references = [
        ...parameters.matchAll(/\$\(\s*['"]([^'"]+)['"]\s*\)/g),
        ...parameters.matchAll(/\$node\[\s*['"]([^'"]+)['"]\s*\]/g),
      ];
      for (const [, referencedNode] of references) {
        assert(nodeNames.has(referencedNode), `${node.name} references missing node ${referencedNode}`);
      }
      if (node.type === 'n8n-nodes-base.code') {
        assert.doesNotThrow(() => new Function(node.parameters.jsCode), `${node.name} code should parse`);
      }
    }

    for (const name of ['Webhook', 'Webhook1']) {
      const node = workflow.nodes.find((entry) => entry.name === name);
      if (!node) continue;
      assert.equal(node.parameters.authentication, 'headerAuth', `${node.name} must require Header Auth`);
    }

    if (file.startsWith('Lead Management')) {
      const apifyNodes = workflow.nodes.filter((node) => String(node.parameters?.url || '').includes('api.apify.com'));
      assert(apifyNodes.length > 0);
      for (const node of apifyNodes) {
        assert.equal(node.parameters.authentication, 'genericCredentialType', `${node.name} must use an Apify credential`);
        assert.equal(node.parameters.genericAuthType, 'httpBearerAuth', `${node.name} must use bearer credentials`);
        const headers = node.parameters.headerParameters?.parameters || [];
        assert(!headers.some((header) => String(header.name).toLowerCase() === 'authorization'), `${node.name} must not embed a bearer token`);
      }

      for (const name of ['Notify Bridge - Lead Gen Complete1', 'Notify Bridge - Invalid Lead Source']) {
        const node = workflow.nodes.find((entry) => entry.name === name);
        const secretHeader = node.parameters.headerParameters.parameters.find((header) => header.name.toLowerCase() === 'x-callback-secret');
        assert.match(secretHeader.value, /\$env\.SMADY_N8N_CALLBACK_SECRET/);
      }
    }
  });
}
