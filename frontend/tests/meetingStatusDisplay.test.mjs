import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const meetingPage = await readFile(new URL('../src/pages/Meetings.tsx', import.meta.url), 'utf8');

test('confirmed and scheduled meetings with links render a join link', () => {
  assert.match(
    meetingPage,
    /m\.meeting_link\s*&&\s*\(m\.status === "Scheduled" \|\| m\.status === "Confirmed"\)\s*&&\s*\(/,
  );
  assert.match(meetingPage, /data-testid=\{`join-meeting-\$\{m\.id\}`\}/);
});
