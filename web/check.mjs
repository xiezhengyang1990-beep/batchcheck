// Run with Node 18+ using: node web/check.mjs
// Exercise the actual browser bundle using only local, synthetic inputs.
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';

const page = readFileSync(new URL('./index.html',import.meta.url),'utf8');
const code = page.match(/<script id="checker">([\s\S]*?)<\/script>/)[1];
const context = {TextDecoder,TextEncoder};
vm.runInNewContext(code+'\nthis.api = {compare, SAMPLE, MAX_BYTES, MAX_ROWS}',context);
const {compare,SAMPLE,MAX_BYTES,MAX_ROWS} = context.api;
function fake(name,parts) {
  const file=new Blob([parts]);
  file.name=name;
  return file;
}
function stats(r){
  return [r.counts[0],r.lines,r.seen,r.tally.missing,r.tally.duplicate,r.tally.extra,r.tally.error];
}
test('bundled example counts unique IDs',async()=>{
  const r=await compare(SAMPLE);
  assert.deepEqual(stats(r),[5,5,3,2,1,1,1]);
  assert.equal(r.rows[1].out.join(','),'1,3');
  assert.equal(r.rows[2].err[0],1);
  assert.equal(r.rows.find(x=>x.key==='X').input,0);
});
test('omit the error list and C becomes unmatched',async()=>{
  const r=await compare(SAMPLE.slice(0,2));
  assert.deepEqual(stats(r),[5,4,2,3,1,1,0]);
  assert.equal(r.counts[2],0);
  assert.deepEqual(Array.from(r.rows.filter(x=>x.flags.includes('missing')),x=>x.key),['C','D','E']);
});
test('P5 three-request case with and without the saved error file',async()=>{
  const a=['1','2','3'].map(i=>JSON.stringify({custom_id:'demo-'+i})).join('\n');
  const o='{"custom_id":"demo-1","response":{"status_code":200},"error":null}';
  const e='{"custom_id":"demo-2","error":{"code":"batch_expired"}}';
  assert.deepEqual(stats(await compare([a,o,e])),[3,2,2,1,0,0,1]);
  assert.deepEqual(stats(await compare([a,o])),[3,1,1,2,0,0,0]);
});
test('error-only input and repeated rows across files',async()=>{
  assert.deepEqual(stats(await compare(['A\nB','','A\nB'])),[2,2,2,0,0,0,2]);
  assert.deepEqual(stats(await compare(['A\nB','B\nB','A\nB\nC\nC'])),[2,6,2,0,2,1,3]);
});
test('inline error indicators and HTTP error status, without counting success',async()=>{
  const b=[{custom_id:'A',error:{code:'expired'}},{custom_id:'B',response:{status_code:429}},{custom_id:'C',error:null}];
  const r=await compare(['A\nB\nC',b.map(x=>JSON.stringify(x)).join('\n')]);
  assert.equal(r.tally.error,2);
  assert.equal(r.review,2);
});
test('do not retain input bodies or error details in the result',async()=>{
  const value='{"custom_id":"A","body":{"custom_id":"hidden","input":"private"}}';
  const r=await compare([value,'{"custom_id":"A","error":{"code":"private_code"}}']);
  assert(!/private|hidden/.test(JSON.stringify(r)));
  assert.equal(r.seen,1);
});
test('leading zeroes, case, Unicode, BOM, blank lines and line numbers',async()=>{
  const r=await compare(['\uFEFF001\r\n\r\n1\nA\n编号','001\ra\n编号']);
  assert.deepEqual(stats(r),[4,3,2,2,0,1,0]);
  assert.equal(r.rows[1].input,3);
});
test('files, chunk boundaries and multi-byte IDs',async()=>{
  const b='{"custom_id":"A","body":"';
  const json=b+'x'.repeat(256*1024-b.length-1)+'中文"}\n{"custom_id":"B"}';
  const r=await compare([fake('input.jsonl',json),fake('out.ndjson','{"custom_id":"B"}\n{"custom_id":"A"}')]);
  assert.deepEqual(stats(r),[2,2,2,0,0,0,0]);
  const b2=b+'x'.repeat(256*1024-b.length-3)+'"}\r\n{"custom_id":"B"}';
  assert.equal((await compare([fake('input.jsonl',b2),'B'])).rows[1].input,2);
});
test('duplicate results stay distinct from duplicate originals',async()=>{
  await assert.rejects(compare(['A\nA','A']),/repeats/);
  const r=await compare(['A','A\nA']);
  assert.equal(r.tally.duplicate,1);
});
test('special property names and markup remain plain IDs',async()=>{
  const a='__proto__\nconstructor\n<svg onload=alert(1)>';
  assert.equal((await compare([a,a])).seen,3);
  assert(!page.match(/innerHTML\s*=(?!\s*sampleMap\()/));
});
test('duplicate JSON keys, escaped spellings, malformed rows and bad IDs',async()=>{
  for(const bad of ['{"custom_id":"hello","custom_id":"A"}','{"cus\\u0074om_id":"A","custom_id":"B"}','{oops}','{"custom_id":" A"}','{"custom_id":123}','{"id":"A"}','A\tB','A,1','a\u202E','A\n{"custom_id":"B"}','[1,2]','abc ','A'.repeat(257)]) {
    await assert.rejects(compare(['A',bad]));
  }
});
test('reject empty inputs, invalid UTF-8 and invalid file types',async()=>{
  for(const inputs of [['','A'],['A','',''],['A',fake('bad.jsonl','A')],['A',fake('a.txt',new Uint8Array([0xff]))],['A',fake('a.xlsx','A')]]) {
    await assert.rejects(compare(inputs));
  }
});
test('limits and large synthetic list',async()=>{
  const ids=Array.from({length:MAX_ROWS},(_,i)=>String(i)).join('\n');
  assert.equal((await compare([ids,ids])).seen,MAX_ROWS);
  await assert.rejects(compare([ids+'\nmore','1']),/50,000/);
  await assert.rejects(compare(['A',{name:'large.txt',size:MAX_BYTES+1}]),/64 MiB/);
  await assert.rejects(compare(['A','x'.repeat(1024*1024+1)]),/too long|exceeds/);
});
test('no third-party resources, storage, upload or tracking in the checker',()=>{
  assert(page.includes("connect-src 'none'") && page.includes("form-action 'none'"));
  assert(!/<(img|script|iframe|object|embed|form|style)[^>]*(src|action|href|data)=/i.test(page));
  assert(!/\b(fetch|XMLHttpRequest|sendBeacon|localStorage|sessionStorage|indexedDB|WebSocket|document\.cookie)\b/.test(page));
  const external=Array.from(page.matchAll(/href="(https?:[^"]+)"/g),m=>m[1]);
  assert(external.every(url=>/^https:\/\/github\.com\/xiezhengyang1990-beep\/batchcheck(?:$|\/issues\/new\?)/.test(url)));
});

test('Pages embeds the exact clean offline app and never serializes a live report', async () => {
  const {execFileSync}=await import('node:child_process');
  const {fileURLToPath}=await import('node:url');
  const path=fileURLToPath(new URL('./build-pages.mjs',import.meta.url));
  const output=execFileSync(process.execPath,[path],{encoding:'utf8'});
  const block=output.match(/<script id="offline-copy">([\s\S]*?)<\/script>\n/);
  assert(block);
  assert.equal(output.replace(block[0],''),page);
  const link={};
  let embedded;
  const env={Uint8Array,atob,Blob,URL:{createObjectURL(file){embedded=file;return 'blob:test';}},
    document:{getElementById(id){assert.equal(id,'offline');return link;}}};
  vm.runInNewContext(block[1],env);
  assert.equal(link.href,'blob:test');
  assert.equal(embedded.type,'text/html;charset=utf-8');
  assert.equal(await embedded.text(),page);
});
