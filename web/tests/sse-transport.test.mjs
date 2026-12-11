import assert from "node:assert/strict";
import test from "node:test";

import { readEventStream } from "../lib/sse.js";

test("partial response followed by a broken transport is incomplete", async () => {
  const line = new TextEncoder().encode('data: {"type":"text","text":"半句"}\n\n');
  let sent = false;
  const stream = new ReadableStream({
    pull(controller) {
      if (sent) controller.error(new TypeError("connection terminated"));
      else controller.enqueue(line);
      sent = true;
    }
  }, { highWaterMark: 0 });
  const seen = [];
  await assert.rejects(readEventStream(stream, event => seen.push(event)), error => error.incomplete === true);
  assert.deepEqual(seen, [{ type: "text", text: "半句" }]);
});
