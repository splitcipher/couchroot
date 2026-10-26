'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),vm=require('node:vm');
const {createRequire}=require('node:module');
const {Journal,hash}=require('../agent/service/policy');
const source=path.resolve(__dirname,'../agent/service/api.js');
const localRequire=createRequire(source);
async function fixture(run, allowPublicShell=true, audit=null){
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'api-timing-'));
 let handler,now=0,mode='ok',enabled=true,sequence=0;
 const calls=[],raw=Buffer.from('synthetic enrolled peer'),socket={authorized:true,getPeerCertificate:()=>({raw})};
 const journal=new Journal(path.join(dir,'requests.json'));
 const begin=journal.begin.bind(journal),finish=journal.finish.bind(journal);
 journal.begin=(value,syncs)=>{calls.push('begin');now+=11;if(mode==='begin-sync-fails'){syncs.file_sync={ms:7,calls:1};throw Error('storage failed');}if(mode==='begin-fails')throw Error('storage failed');begin(value);};
 journal.finish=(id,result)=>{calls.push('finish');now+=17;if(mode==='finish-fails')throw Error('storage failed');finish(id,result);};
 const worker=async(op)=>{
  calls.push('worker');now+=23;
  if(!['file.read','job.status','job.output','file.status'].includes(op.op))assert.equal(journal.rows.at(-1).state,'submitted');
  if(mode==='unknown')throw Error('transport lost');
  if(mode==='failed')throw Object.assign(Error('confirmed worker refusal'),{outcome:'failed'});
  if(op.op==='file.read')return {data:Buffer.from('bytes'),sha256:hash('bytes'),offset:0};
  return {exit_code:0,timed_out:false,state:'running'};
 };
 const context={module:{exports:{}},Buffer,process:{hrtime:start=>{
  const value=[Math.floor(now/1000),(now%1000)*1e6];
  if(!start)return value;
  const ns=(value[0]-start[0])*1e9+value[1]-start[1];return [Math.floor(ns/1e9),ns%1e9];
 }},require:name=>name==='https'?{createServer:(_,callback)=>{handler=callback;return {on:()=>{}};}}:localRequire(name)};
 vm.runInNewContext(fs.readFileSync(source,'utf8'),context,{filename:source});
 context.module.exports.createApi({credentials:{},clientPin:hash(raw),journal,allowPublicShell,audit,setEnabled:()=>{},agent:{status:()=>({device:'qn90a',connected:enabled,worker_ready:true,admission_held:false,selected_implementation:'managed'}),start:()=>{enabled=true;},stop:()=>{enabled=false;},rehearseNative:async()=>({rehearsed:true}),nativeSdkHost:async value=>({action:value.action,tag:value.plan.tag}),nativeHub:async value=>({[value.action]:{device:value.model}}),operation:worker,execute:()=>worker({op:'exec'})}});
 async function request(route='/v1/op',operation,extra={}){
  const id=extra.id||'timing-fixture-'+String(++sequence).padStart(4,'0');
  operation=operation||{op:'job.start',id:'timing-job-'+id.slice(-8),command:'true',timeout_ms:2000,profile:'root'};
  const value=extra.body||(route==='/v1/exec'?{id,command:'true',timeout_ms:2000}:{id,operation});
  const req={method:extra.method||'POST',url:route,socket:extra.socket||socket,headers:{connection:'keep-alive',...extra.headers},setTimeout:()=>{},async *[Symbol.asyncIterator](){now+=5;yield Buffer.from(JSON.stringify(value));}};
  const response={id};
  await handler(req,{writeHead:(status,headers)=>{response.status=status;response.headers=headers;},end:bytes=>{response.body=bytes;}});
  response.syncCalls={};
  response.metrics=Object.fromEntries((response.headers['Server-Timing']||'').split(', ').filter(Boolean).map(part=>{const [key,parameters]=part.split(';dur='),[value,desc]=parameters.split(';desc=');assert.match(value,/^\d+\.\d{3}$/);if(desc){assert.match(desc,/^"[1-9]\d* calls"$/);response.syncCalls[key]=Number(desc.match(/\d+/)[0]);}return [key,Number(value)];}));
  return response;
 }
 try{await run({request,journal,calls,mode:value=>{mode=value;},enabled:value=>{enabled=value;},socket,audit});}
 finally{fs.rmSync(dir,{recursive:true,force:true});}
}
test('phase durations preserve journal/worker ordering and reset on keep-alive',()=>fixture(async f=>{
 for(const route of ['/v1/op','/v1/exec']){
  const r=await f.request(route);assert.equal(r.status,200);
  assert.deepEqual(r.metrics,{journal_begin:11,worker:23,journal_finish:17,handler:56});
  assert.equal(f.journal.rows.at(-1).state,'completed');
 }
 assert.deepEqual(f.calls,['begin','worker','finish','begin','worker','finish']);
 const read=await f.request('/v1/op',{op:'job.status',id:'timing-job-valid-1'});
 assert.deepEqual(read.metrics,{worker:23,handler:28});assert.equal(f.journal.rows.length,2);
 const binary=await f.request('/v1/files/read',{op:'file.read',transfer_id:'a'.repeat(32),offset:0,length:5});
 assert.deepEqual(binary.metrics,{worker:23,handler:28});assert.equal(binary.body.toString(),'bytes');
 assert.equal(binary.headers['X-SHA256'],hash('bytes'));assert.equal(binary.headers['Content-Length'],5);
}));
test('failed and unknown operations measure attempted phases without replay',()=>fixture(async f=>{
 f.mode('unknown');const lost=await f.request();assert.equal(lost.status,409);
 assert.deepEqual(lost.metrics,{journal_begin:11,worker:23,handler:39});
 assert.equal(JSON.parse(lost.body).outcome,'unknown');assert.equal(f.journal.rows[0].state,'submitted');
 const replay=await f.request('/v1/op',{op:'job.start',id:'timing-job-replay-1',command:'true',timeout_ms:1000,profile:'root'},{id:lost.id});
 assert.deepEqual(replay.metrics,{journal_begin:11,handler:16});assert.equal(f.calls.filter(x=>x==='worker').length,1);
 f.mode('failed');const failed=await f.request();assert.equal(JSON.parse(failed.body).outcome,'failed');
 assert.deepEqual(failed.metrics,{journal_begin:11,worker:23,journal_finish:17,handler:56});
 assert.equal(f.journal.rows.at(-1).state,'completed');
}));
test('journal failures remain failed/uncertain and never fabricate unattempted phases',()=>fixture(async f=>{
 f.mode('begin-fails');const begin=await f.request();
 assert.equal(JSON.parse(begin.body).outcome,'rejected');assert.deepEqual(begin.metrics,{journal_begin:11,handler:16});
 assert.deepEqual(f.calls,['begin']);assert.equal(f.journal.rows.length,0);
 f.mode('finish-fails');const finish=await f.request();
 assert.equal(JSON.parse(finish.body).outcome,'unknown');
 assert.deepEqual(finish.metrics,{journal_begin:11,worker:23,journal_finish:17,handler:56});
 assert.equal(f.journal.rows[0].state,'submitted');assert.deepEqual(f.calls,['begin','begin','worker','finish']);
}));
test('unenrolled, browser, invalid and unavailable requests disclose no phase timing',()=>fixture(async f=>{
 for(const extra of [{socket:{...f.socket,authorized:false}},{socket:{...f.socket,getPeerCertificate:()=>({raw:Buffer.from('foreign peer')})}},{headers:{origin:'https://example.invalid'}}]){
  const r=await f.request('/v1/op',{op:'job.start'},extra);assert.equal(r.status,403);assert.deepEqual(r.metrics,{});
 }
 const invalid=await f.request('/v1/op',{op:'unknown'});assert.deepEqual(invalid.metrics,{});
 f.enabled(false);const unavailable=await f.request();assert.equal(unavailable.status,503);assert.deepEqual(unavailable.metrics,{});
 assert.deepEqual(f.calls,[]);
}));

test('failed journal sync reaches the authenticated timing header without worker dispatch',()=>fixture(async f=>{
 f.mode('begin-sync-fails');const r=await f.request();assert.equal(r.status,409);
 assert.equal(JSON.parse(r.body).outcome,'rejected');
 assert.deepEqual(r.metrics,{journal_begin:11,journal_begin_file_sync:7,handler:16});
 assert.deepEqual(r.syncCalls,{journal_begin_file_sync:1});assert.deepEqual(f.calls,['begin']);
}));

test('broad public command paths are opt-in and never reach the worker by default',()=>fixture(async f=>{
 const exec=await f.request('/v1/exec');assert.equal(exec.status,403);assert.equal(JSON.parse(exec.body).outcome,'rejected');
 const rootJob=await f.request('/v1/op',{op:'job.start',id:'denied-root-job-01',command:'touch /tmp/denied',timeout_ms:1000,profile:'root'});
 const appJob=await f.request('/v1/op',{op:'job.start',id:'denied-app-job-001',command:'touch /tmp/denied',timeout_ms:1000,profile:'app'});
 const appExec=await f.request('/v1/op',{op:'app.exec',command:'touch /tmp/denied',timeout_ms:1000});
 for(const r of [rootJob,appJob,appExec]){assert.equal(r.status,403);assert.equal(JSON.parse(r.body).outcome,'rejected');}
 assert.deepEqual(f.calls,[]);assert.deepEqual(f.journal.rows,[]);
},false));

test('structured SDK rescue finalization remains available with public shell disabled',()=>fixture(async f=>{
 const plan={schema:1,model:'qn90a',firmware:'T-NKM2AKUC-2310.0',architecture:'armv7l',boot_id:'00000000-0000-4000-8000-000000000001',code_directory:'/opt/couchroot-native-recovery/'+'a'.repeat(32)+'/code',binary_sha256:'b'.repeat(64),expected:'127.0.0.1',target:'192.0.2.30',tag:'c'.repeat(32),delay_seconds:120};
 const {json}=require('../agent/service/native-rescue');
 const body={id:'sdk-host-public-off-01',action:'retire',plan,plan_sha256:hash(json(plan)),worker_sha256:'d'.repeat(64)};
 const result=await f.request('/v1/native/sdk-host',null,{body});assert.equal(result.status,202);
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(f.journal.rows.at(-1).state,'completed');
 assert.ok(!f.calls.includes('worker'),'the generic worker operation path is not used');
},false));

test('structured Hub inspection remains available with public shell disabled',()=>fixture(async f=>{
 const body={id:'hub-public-off-0001',action:'snapshot',model:'qn90a',firmware:'T-NKM2AKUC-2310.0',architecture:'armv7l',boot_id:'00000000-0000-4000-8000-000000000001'};
 const result=await f.request('/v1/native/hub',null,{body});assert.equal(result.status,202);
 await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));
 const status=await f.request('/v1/native/status',null,{method:'GET'});assert.equal(JSON.parse(status.body).operation.state,'completed');
 assert.equal(f.journal.rows.at(-1).state,'completed');
 assert.ok(!f.calls.includes('worker'),'the generic worker operation path is not used');
},false));

test('closed operation schemas reject unknown fields and malformed values before dispatch',()=>fixture(async f=>{
 const invalid=[
  {op:'file.open',path:'/opt/couchroot-agent/files/a',extra:true},
  {op:'file.open',path:'relative'},
  {op:'file.read',transfer_id:'a'.repeat(32),offset:0,length:1048577},
  {op:'job.start',id:'valid-job-id-0001',command:'true',timeout_ms:1000,profile:'other'},
  {op:'job.output',id:'valid-job-id-0001',stdout_cursor:0,stderr_cursor:0,extra:1},
  {op:'helper.release',helper_id:'bad'},
 ];
 for(const operation of invalid){const r=await f.request('/v1/op',operation);assert.equal(r.status,409);assert.equal(JSON.parse(r.body).outcome,'rejected');}
 assert.deepEqual(f.calls,[]);assert.deepEqual(f.journal.rows,[]);
}));

test('audit covers lifecycle, native, archive and agent state operations',()=>{
 const events=[];
 const audit={record:event=>events.push(event),status:()=>({healthy:true})};
 return fixture(async f=>{
  assert.equal((await f.request('/v1/disable',null,{body:{}})).status,200);
  assert.equal((await f.request('/v1/enable',null,{body:{}})).status,200);
  const rehearsal={id:'native-audit-request-1',manifest_sha256:'a'.repeat(64),runtime_sha256:'b'.repeat(64)};
  assert.equal((await f.request('/v1/native/rehearse',null,{body:rehearsal})).status,202);
  await new Promise(resolve=>setImmediate(resolve));
  const archive=await f.request('/v1/journal/archive',null,{body:{expected_sha256:f.journal.digest()}});
  assert.equal(archive.status,200);
  const status=await f.request('/v1/status',null,{method:'GET'});
  assert.deepEqual(JSON.parse(status.body).audit,{healthy:true});
  assert.deepEqual(events.map(e=>[e.operation,e.outcome,e.completion]),[
   ['agent.disable','accepted','pending'],
   ['agent.disable','completed','confirmed'],
   ['agent.enable','accepted','pending'],
   ['agent.enable','completed','confirmed'],
   ['native.rehearse','accepted','pending'],
   ['native.rehearse','completed','confirmed'],
   ['journal.archive','accepted','pending'],
   ['journal.archive','completed','confirmed'],
  ]);
 },true,audit);
});

test('terminal audit failure never rewrites a confirmed command result',()=>{
 const events=[];
 const audit={
  record:event=>{
   if(event.outcome==='completed')throw Error('injected audit append failure');
   events.push(event);
  },
  status:()=>({healthy:false}),
 };
 return fixture(async f=>{
  const result=await f.request('/v1/exec');
  assert.equal(result.status,200);
  assert.equal(result.headers['X-Audit-Degraded'],'true');
  assert.equal(JSON.parse(result.body).exit_code,0);
  assert.equal(f.journal.rows.at(-1).state,'completed');
  assert.deepEqual(events.map(e=>e.outcome),['accepted']);
  assert.deepEqual(f.calls,['begin','worker','finish']);
  const rehearsal={id:'native-audit-request-3',manifest_sha256:'a'.repeat(64),runtime_sha256:'b'.repeat(64)};
  assert.equal((await f.request('/v1/native/rehearse',null,{body:rehearsal})).status,202);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(f.journal.rows.find(r=>r.id===rehearsal.id).state,'completed');
  assert.deepEqual(events.map(e=>e.operation),['exec','native.rehearse']);
  assert.equal((await f.request('/v1/enable',null,{body:{}})).status,200);
 },true,audit);
});

test('audit failure before dispatch blocks commands and native tasks',()=>{
 const audit={record:()=>{throw Error('audit unavailable');},status:()=>({healthy:false})};
 return fixture(async f=>{
  const command=await f.request('/v1/op');
  assert.equal(command.status,409);
  const rehearsal={id:'native-audit-request-2',manifest_sha256:'a'.repeat(64),runtime_sha256:'b'.repeat(64)};
  const native=await f.request('/v1/native/rehearse',null,{body:rehearsal});
  assert.equal(native.status,409);
  assert.deepEqual(f.calls,[]);
  assert.deepEqual(f.journal.rows,[]);
 },true,audit);
});

test('audit export, retirement and request reconciliation stay authenticated and paginated',()=>{
 const calls={events:[],retire:null,export:null,request:null};
 const audit={
  record:event=>calls.events.push(event),
  status:()=>({healthy:true,sequence:8,head_sha256:'a'.repeat(64)}),
  exportEvents:(after,limit)=>{calls.export={after,limit};return{schema:1,events:[{sequence:after+1}],next_after:after+1,has_more:false,status:audit.status()};},
  eventsForRequest:id=>{calls.request=id;return id==='reconcile-request-0001'?[{request_id:id,sequence:4}]:calls.events.filter(event=>event.request_id===id);},
  retireArchives:value=>{calls.retire=value;return{retired_events:4,retired_through_sequence:value.through_sequence,status:audit.status()};},
 };
 return fixture(async f=>{
  const exported=await f.request('/v1/audit?after=4&limit=2',null,{method:'GET'});
  assert.equal(exported.status,200);
  assert.deepEqual(calls.export,{after:4,limit:2});
  assert.equal(JSON.parse(exported.body).events[0].sequence,5);
  assert.equal((await f.request('/v1/audit?after=bad',null,{method:'GET'})).status,400);
  assert.equal((await f.request('/v1/audit?limit=501',null,{method:'GET'})).status,400);

  const id='reconcile-request-0001';
  f.journal.begin({id,command:'true',timeout_ms:1000});
  f.journal.finish(id,{exit_code:0,timed_out:false});
  const reconciled=await f.request('/v1/requests/'+id,null,{method:'GET'});
  assert.equal(reconciled.status,200);
  assert.equal(JSON.parse(reconciled.body).request.id,id);
  assert.equal(calls.request,id);
  assert.equal((await f.request('/v1/requests/missing-request-0001',null,{method:'GET'})).status,404);

  const retire=await f.request('/v1/audit/retire',null,{body:{
   id:'audit-retirement-0001',
   expected_head_sha256:'a'.repeat(64),
   expected_sequence:7,
   through_sequence:4,
  }});
  assert.equal(retire.status,200);
  assert.equal(calls.retire.caller_sha256,hash(f.socket.getPeerCertificate().raw));
  assert.equal(calls.retire.expected_head_sha256,'a'.repeat(64));
  assert.equal(calls.retire.expected_sequence,7);
  assert.equal(calls.retire.request_id,'audit-retirement-0001');
  assert.equal(calls.retire.through_sequence,4);
  assert.equal(calls.events.at(-1).operation,'audit.retire');
  assert.equal(calls.events.at(-1).outcome,'completed');
  const auditOnly=await f.request('/v1/requests/audit-retirement-0001',null,{method:'GET'});
  assert.equal(auditOnly.status,200);
  assert.equal(JSON.parse(auditOnly.body).request,null);
  assert.equal(JSON.parse(auditOnly.body).audit.events[0].operation,'audit.retire');
 },true,audit);
});
