const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');

const deviceSource=fs.readFileSync('web/device.js','utf8');
function context(model) {
  const w={};
  const platform={systeminfo:{getPropertyValue(name,ok,fail){
    platform.calls=(platform.calls||0)+1;
    if(name!=='BUILD')throw new Error('wrong property');
    if(model instanceof Error){fail(model);return;}
    ok({model});
  }}};
  vm.runInNewContext(deviceSource,{window:w});
  return {w,platform};
}

test('unified Hub detects both exact models and caches identity',()=>{
  for(const [model,id] of [['QN85QN90AAFXZA','qn90a'],['QN55S90DAFXZA','s90d']]){
    const x=context(model);let first,second;
    x.w.HubDevice.identify(x.platform,value=>first=value,assert.fail);
    x.w.HubDevice.identify(x.platform,value=>second=value,assert.fail);
    assert.equal(first,id);assert.equal(second,id);assert.equal(x.w.HubDevice.current(),id);
    assert.equal(x.platform.calls,1);
  }
});

test('concurrent identification shares one systeminfo request',()=>{
  const x=context('QN55S90DAFXZA'),ids=[];
  x.w.HubDevice.identify(x.platform,id=>ids.push(id),assert.fail);
  x.w.HubDevice.identify(x.platform,id=>ids.push(id),assert.fail);
  assert.deepEqual(ids,['s90d','s90d']);assert.equal(x.platform.calls,1);
});

test('unknown models and API failures do not fall back to another TV',()=>{
  for(const model of ['UNSUPPORTED',new Error('unavailable')]){
    const x=context(model);let error;
    x.w.HubDevice.identify(x.platform,()=>assert.fail('unexpected identity'),value=>error=value);
    assert.ok(error&&error.message);assert.equal(x.w.HubDevice.current(),null);
  }
});

test('desktop preview retains its S90D fixture without a TV API',()=>{
  const w={};vm.runInNewContext(deviceSource,{window:w});let id;
  w.HubDevice.identify(null,value=>id=value,assert.fail);
  assert.equal(id,'s90d');
});

test('the same idle script activates only on QN90A',()=>{
  const idleSource=fs.readFileSync('web/qn90a-idle.js','utf8');
  for(const [model,expected] of [['QN85QN90AAFXZA',true],['QN55S90DAFXZA',false]]){
    const listeners={},timers=[];
    const w={document:{hidden:false,addEventListener:(name,fn)=>listeners[name]=fn},performance:{now:()=>0},setTimeout:()=>{timers.push(true);return timers.length;},clearTimeout:()=>{}};
    w.tizen={application:{launch:()=>{}},systeminfo:{getPropertyValue:(name,ok)=>ok({model})}};
    vm.runInNewContext(deviceSource,{window:w});vm.runInNewContext(idleSource,{window:w});
    assert.equal(!!w.QN90AIdleState,expected);assert.equal(timers.length>0,expected);
  }
});

test('telemetry waits for runtime identity and unknown models never touch preferences',()=>{
  const telemetrySource=fs.readFileSync('web/telemetry.js','utf8');
  for(const [model,id,path] of [
    ['QN85QN90AAFXZA','qn90a','/v1/devices/qn90a'],
    ['QN55S90DAFXZA','s90d','/v1/s90d'],
  ]){
    const w={URL};vm.runInNewContext(deviceSource,{window:w});vm.runInNewContext(telemetrySource,{window:w,URL});
    const platform={systeminfo:{getPropertyValue:(name,ok)=>ok({model})},filesystem:{resolve:(name,ok)=>ok({resolve(){throw {name:'NotFoundError'};}})}};
    let value;w.HubTelemetry.create(platform,{}).load(result=>value=result,assert.fail);
    assert.equal(value.endpoint,'https://receiver.example.invalid/v1/devices/'+id);
    assert.equal(w.HubTelemetry.validate({schema:1,enabled:true,endpoint:'https://nas'+path}).endpoint,'https://nas'+path);
    assert.throws(()=>w.HubTelemetry.validate({schema:1,enabled:true,endpoint:'https://nas/v1/devices/'+(id==='qn90a'?'s90d':'qn90a')}));
  }
  const w={URL};vm.runInNewContext(deviceSource,{window:w});vm.runInNewContext(telemetrySource,{window:w,URL});
  let error,reads=0;
  const platform={systeminfo:{getPropertyValue:(name,ok)=>ok({model:'UNSUPPORTED'})},filesystem:{resolve:()=>reads++}};
  w.HubTelemetry.create(platform,{}).load(()=>assert.fail('unexpected preferences'),value=>error=value);
  assert.ok(error&&error.message);assert.equal(reads,0);
});
