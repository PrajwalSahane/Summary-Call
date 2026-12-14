import test from "node:test";
import assert from "node:assert/strict";
import { escape, query, n, usd, seconds } from "../format.js";

test("API text cannot become markup in table cells or attributes", () => {
  assert.equal(
    escape("<img onerror=\"run()\"> & 'x'"),
    "&lt;img onerror=&quot;run()&quot;&gt; &amp; &#39;x&#39;",
  );
});
test("unknown readings remain distinct from measured zero", () => {
  for (const format of [n, usd, seconds]) {
    assert.equal(format(null), "Not recorded");
    assert.notEqual(format(0), "Not recorded");
  }
  assert.equal(usd("0.0012"), "$0.0012");
});
test("filter serialization round-trips special characters without introducing parameters", () => {
  const value = "model/a?x=1&customer=hidden";
  const params = new URLSearchParams(
    query({ model: value, company: "", status: "failed" }),
  );
  assert.equal(params.get("model"), value);
  assert.equal(params.has("customer"), false);
  assert.equal(params.has("company"), false);
  assert.equal(params.get("status"), "failed");
});
