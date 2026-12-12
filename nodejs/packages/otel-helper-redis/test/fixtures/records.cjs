'use strict';
// The helper's failure records written to stdout while `fn` runs (no logs
// exporter: the stdout fallback), and its result or error.
async function captureRecords(fn) {
  const original = process.stdout.write;
  const records = [];
  process.stdout.write = function write(chunk, ...rest) {
    const text = String(chunk);
    if (!text.startsWith('{"time":')) return original.call(this, chunk, ...rest);
    for (const line of text.split('\n')) if (line !== '') records.push(JSON.parse(line));
    return true;
  };
  let error;
  try {
    await fn();
    await new Promise((resolve) => setImmediate(resolve)); // the contribs end their spans in promise callbacks
  } catch (err) {
    error = err;
    await new Promise((resolve) => setImmediate(resolve));
  } finally {
    process.stdout.write = original;
  }
  return { records, error };
}

module.exports = { captureRecords };
