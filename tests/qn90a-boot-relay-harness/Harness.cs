using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Runtime.InteropServices;

// The relay runs unmodified production control flow against real temporary files.
// Native ABI calls are supplied by the local stub; no target code or TV is used.
static class Harness {
 [DllImport("boot-test-native")] static extern void test_reset(int ready,int power,string fg,int rejects);
 [DllImport("boot-test-native")] static extern void test_fail_stage(int stage,int result);
 [DllImport("boot-test-native")] static extern void test_block_send(int value);
 [DllImport("boot-test-native")] static extern void test_release_send();
 [DllImport("boot-test-native")] static extern void test_block_create(int value);
 [DllImport("boot-test-native")] static extern void test_release_create();
 [DllImport("boot-test-native")] static extern void test_timer_result(int value);
 [DllImport("boot-test-native")] static extern int test_sends();
 [DllImport("boot-test-native")] static extern void test_hint_result(int value);
 [DllImport("boot-test-native")] static extern int test_hint_calls();
 [DllImport("boot-test-native")] static extern int test_outstanding_controls();
 static readonly Func<Boot.LaunchResult> RealLaunch=Boot.Launch;
 static readonly Func<IntPtr,int> RealHint=Boot.LoadingHint;
 static string root=""; static double clock; static int exits; static Boot.Snapshot observed;
 static readonly System.Collections.Generic.Dictionary<string,string> settings=new System.Collections.Generic.Dictionary<string,string>(); static int sets; static int setResult; static bool ignoreSet;
 static void Source(string owner,string source){settings[Boot.OwnerKey]=owner;settings[Boot.SourceKey]=source;}
 const string Model="[Version]\nModel=T-NKM2AKUC;\nVersion=T-NKM2AKUC-2310.0;\n";
 static void Assert(bool ok,string reason){if(!ok)throw new Exception(reason);}
 static void Reset(string identity=Model, string uptime="5.0 0",bool architecture=true) {
  if(root!=""&&Directory.Exists(root))Directory.Delete(root,true);
  root=Path.Combine(Path.GetTempPath(),"qn90a-relay-"+Guid.NewGuid().ToString("N"));
  clock=100;exits=0;observed=new Boot.Snapshot{Foreground=Boot.Viewer,Power=0};
  test_reset(1,0,Boot.Viewer,0);test_block_send(0);test_block_create(0);test_timer_result(1);
  Boot.DiagnosticDirectory=Path.Combine(root+"-data");Directory.CreateDirectory(Boot.DiagnosticDirectory);
  Boot.Root=root;Boot.ArchitectureOk=()=>architecture;Boot.Clock=()=>clock;Boot.Exit=_=>Interlocked.Increment(ref exits);
  Boot.ReadFile=p=>p=="/etc/prd_info.ini"?identity:p=="/proc/uptime"?uptime:p=="/proc/sys/kernel/random/boot_id"?"00000000-0000-4000-8000-000000000041\n":throw new Exception("unexpected read");
  settings.Clear();sets=0;setResult=0;ignoreSet=false;Boot.rearm="not-run";
  Boot.GetSetting=k=>settings.TryGetValue(k,out var v)?v:null;Boot.SetSetting=(k,v)=>{sets++;if(setResult==0&&!ignoreSet)settings[k]=v;return setResult;};
  Boot.Observe=()=>observed;Boot.Launch=RealLaunch;Boot.LoadingHint=RealHint;Boot.timings.Clear();Boot.beforeSnapshots=Boot.afterSnapshots=0;Boot.hintAttempted=false;Boot.hintResult=int.MinValue;
  Boot.terminal=false;Boot.sendPossible=false;Boot.owned=false;Boot.wake=false;Boot.boot="";Boot.outcome="entry";Boot.foreground=null;
  Boot.started=Boot.bootUptime=Boot.deadline=Boot.nextAttempt=0;Boot.attempts=Boot.stable=0;Boot.lastStage=null;Boot.lastResult=null;Boot.launchHistory.Clear();Boot.work=null;Boot.workKind="";
 }
 static JsonElement Status()=>JsonDocument.Parse(File.ReadAllText(Path.Combine(root,"status.json"))).RootElement.Clone();
 static void Pump(int count=1) { for(int i=0;i<count;i++){Boot.Tick(IntPtr.Zero);if(Boot.work!=null) SpinWait.SpinUntil(()=>Boot.work.IsCompleted,1000);} }
 static void WaitFor(Func<bool> condition,string why,int timeout=3000){Assert(SpinWait.SpinUntil(condition,timeout),why);}
 static void DriveUntil(Func<bool> condition,string why,int iterations=30){for(int i=0;i<iterations&&!condition();i++){Pump();clock+=0.3;}Assert(condition(),why);}
 static void Case(string name,Action test){test();Console.WriteLine("PASS "+name);}
 static int Main(string[] args){
  var native=NativeLibrary.Load(args[0]);NativeLibrary.SetDllImportResolver(typeof(Boot).Assembly,(name,assembly,path)=>native);
  if(args.Length>1 && args[1]=="--process-hang") {
   Reset(uptime:"118 0");root=args[2];Boot.Root=root;Boot.Clock=()=>System.Diagnostics.Stopwatch.GetTimestamp()/(double)System.Diagnostics.Stopwatch.Frequency;Boot.Exit=Environment.Exit;test_block_send(1);
   Assert(Boot.StartRelay(),"subprocess start");bool reported=false;
   while(true){Boot.Tick(IntPtr.Zero);if(test_sends()>0&&!reported){Console.WriteLine("NATIVE_SEND_BLOCKED");Console.Out.Flush();reported=true;}Thread.Sleep(10);}
  }
  Case("identity and uptime refused before claim",()=>{
   foreach(var bad in new[]{"",Model.Replace("2310.0","2301.1"),Model+"Version=T-NKM2AKUC-2310.0;\n",Model.Replace("Model=T-NKM2AKUC;","Model=other;")}){Reset(bad);Assert(!Boot.StartRelay(),"bad identity admitted");Assert(!File.Exists(Path.Combine(root,"claimed")),"bad identity claimed");}
   Reset(architecture:false);Assert(!Boot.StartRelay(),"architecture admitted");Assert(!Directory.Exists(root),"architecture changed filesystem");
   Reset(uptime:"120 0");Assert(Boot.StartRelay()&&Boot.wake,"late start is not a wake watch");Assert(!Directory.Exists(root),"late boot claimed");
   Reset();var read=Boot.ReadFile;Boot.ReadFile=p=>p=="/proc/sys/kernel/random/boot_id"?"not-a-uuid":read(p);Assert(!Boot.StartRelay(),"bad boot ID admitted");Assert(!Directory.Exists(root),"bad boot ID claimed");
  });
  Case("entry diagnostics replace stale state and refusal is nonfatal",()=>{
   Reset(uptime:"120 0");string path=Path.Combine(Boot.DiagnosticDirectory,"entry.json");File.WriteAllText(path,"stale");
   Boot.Entry("main");var entry=JsonDocument.Parse(File.ReadAllText(path)).RootElement;Assert(entry.GetProperty("stage").GetString()=="main","stale diagnostic retained");Assert(entry.GetProperty("boot").GetString()=="00000000-0000-4000-8000-000000000041" && entry.GetProperty("uptime").GetDouble()==120,"main diagnostic lacks boot identity");
   Assert(Boot.StartRelay(),"wake watch refused");var d=JsonDocument.Parse(File.ReadAllText(path)).RootElement;
   Assert(d.GetProperty("stage").GetString()=="wake-watch" && d.GetProperty("uptime").GetDouble()==120,"wrong cutoff diagnostic");
   Assert(!Directory.Exists(root)&&test_sends()==0,"diagnostics caused launch");
   Reset();Boot.DiagnosticDirectory=Path.Combine(root,"missing","data");Assert(Boot.StartRelay(),"diagnostic write failure changed policy");Assert(File.Exists(Path.Combine(root,"claimed")),"claim missing after diagnostic failure");
  });
  Case("atomic actual-file claim and duplicate Start",()=>{
   Reset();Assert(Boot.StartRelay(),"start refused");Assert(File.Exists(Path.Combine(root,"claimed")),"claim missing");
   var first=File.ReadAllText(Path.Combine(root,"status.json"));Assert(!Boot.StartRelay(),"duplicate accepted");Assert(first==File.ReadAllText(Path.Combine(root,"status.json")),"duplicate altered owner's status");
  });
  Case("concurrent duplicate Start has one owner",()=>{
   Reset();var gate=new ManualResetEventSlim(false);var a=Task.Run(()=>{gate.Wait();return Boot.StartRelay();});var b=Task.Run(()=>{gate.Wait();return Boot.StartRelay();});gate.Set();Task.WaitAll(a,b);
   Assert((a.Result?1:0)+(b.Result?1:0)==1,"multiple/no claim owner");Assert(File.Exists(Path.Combine(root,"claimed")),"no claim file");
  });
  Case("hint success rejection and missing API preserve one send",()=>{
   foreach(int mode in new[]{0,-17,1}) {
    Reset();if(mode==1)Boot.LoadingHint=_=>throw new EntryPointNotFoundException();else test_hint_result(mode);
    Assert(Boot.StartRelay(),"start refused");DriveUntil(()=>test_sends()==1,"no send");
    observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};DriveUntil(()=>Boot.terminal,"no terminal");
    var status=Status();Assert(status.GetProperty("hintAttempted").GetBoolean(),"hint missing");
    Assert(status.GetProperty("hintResult").GetInt32()==(mode==1?int.MinValue+1:mode),"hint result wrong");
    Assert(test_sends()==1,"hint changed single send");Assert(mode==1||test_hint_calls()==1,"hint count wrong");
    var timing=status.GetProperty("timings").EnumerateArray().Select(x=>x.GetProperty("name").GetString()).ToArray();
    foreach(string key in new[]{"claim","first-tick","attempt-1-prepare-begin","attempt-1-prepare-end","send-begin","send-return","attempt-1-destroy-begin","attempt-1-destroy-end","hub-first","hub-second","terminal"})Assert(timing.Contains(key),"missing timing "+key);
   }
  });
  Case("timing cap and nonblocking deadline",()=>{
   Reset();Assert(Boot.StartRelay(),"start refused");observed=new Boot.Snapshot{Foreground=null,Power=0};Pump(80);
   Assert(Boot.timings.Count<=30,"timings unbounded");clock=Boot.deadline+1;Assert(Task.Run(()=>Boot.Tick(IntPtr.Zero)).Wait(1000),"timing blocked deadline");Assert(Status().GetProperty("outcome").GetString()=="deadline-no-launch","incorrect deadline");
  });
  Case("already Hub needs stable samples and no physical claim",()=>{
   Reset();observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"no stable confirmation");
   Assert(test_sends()==0,"redundant send");var s=Status();Assert(s.GetProperty("outcome").GetString()=="framework-foreground-stable-physical-unknown","bad success scope");Assert(s.GetProperty("physical_ready").GetString()=="unknown","physical readiness claimed");
  });
  Case("two Hub samples separated by read failure are not stable",()=>{
   Reset();int reads=0;Boot.Observe=()=>{int n=Interlocked.Increment(ref reads);if(n==2)throw new InvalidOperationException();return new Boot.Snapshot{Foreground=Boot.Hub,Power=0};};
   Assert(Boot.StartRelay(),"start");Pump();Pump();Pump();Assert(!Boot.terminal,"stale sample produced stable foreground");DriveUntil(()=>Boot.terminal,"stable recovery");Assert(Status().GetProperty("outcome").GetString()=="framework-foreground-stable-physical-unknown","wrong outcome");
  });
  Case("known foreign foreground cancels with unknown power",()=>{
   Reset();observed=new Boot.Snapshot{Foreground="org.tizen.netflix-app",Power=-1};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"foreign unknown power failed to cancel");Assert(test_sends()==0&&Status().GetProperty("outcome").GetString()=="foreign-foreground","unsafe foreign handling");
  });
  Case("transient foreground and power never submit",()=>{
   Reset();Assert(Boot.StartRelay(),"start");observed=new Boot.Snapshot{Foreground=null,Power=0};Pump(5);Assert(test_sends()==0,"unknown foreground sent");
   observed=new Boot.Snapshot{Foreground=Boot.Viewer,Power=-1};Pump(5);Assert(test_sends()==0,"unknown power sent");
   observed=new Boot.Snapshot{Foreground="org.tizen.netflix-app",Power=0};DriveUntil(()=>Boot.terminal,"foreign not ended");Assert(test_sends()==0&&Status().GetProperty("outcome").GetString()=="foreign-foreground","foreign clobbered");
  });
  Case("definite pre-send errors retry and never send",()=>{
   Reset();test_fail_stage(1,-22);Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"pre-send exhaustion",120);
   Assert(test_sends()==0&&Boot.attempts==3,"pre-send count");Assert(Status().GetProperty("outcome").GetString()=="pre-send-attempts-exhausted","wrong exhaustion");
   var history=Status().GetProperty("launchHistory");Assert(history.GetArrayLength()==3,"history did not retain every pre-send failure");for(int i=0;i<3;i++)Assert(history[i].GetProperty("result").GetInt32()==-22&&!history[i].GetProperty("sent").GetBoolean(),"pre-send evidence incorrect");
  });
  Case("accepted request then stable Hub requires no second send",()=>{
   Reset();Assert(Boot.StartRelay(),"start");DriveUntil(()=>test_sends()==1,"no accepted send");observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};DriveUntil(()=>Boot.terminal,"Hub not confirmed");
   Assert(test_sends()==1&&Status().GetProperty("outcome").GetString()=="framework-foreground-stable-physical-unknown","wrong confirmation");
  });
  Case("foreign app after accepted send cancels without another launch",()=>{
   Reset();Assert(Boot.StartRelay(),"start");DriveUntil(()=>test_sends()==1,"no accepted send");observed=new Boot.Snapshot{Foreground="org.tizen.netflix-app",Power=0};DriveUntil(()=>Boot.terminal,"foreign not cancelled");
   Assert(test_sends()==1&&Status().GetProperty("outcome").GetString()=="foreign-foreground","foreign overwritten");
  });
  Case("post-send negative is uncertain and never resends",()=>{
   Reset();test_reset(1,0,Boot.Viewer,100);Assert(Boot.StartRelay(),"start");DriveUntil(()=>test_sends()==1,"no send");Pump(15);Assert(test_sends()==1,"ambiguous send retried");
   clock=Boot.deadline+1;Pump();Assert(Boot.terminal&&Status().GetProperty("outcome").GetString()=="deadline-launch-uncertain","not uncertain");
  });
  Case("exception before send barrier retries safely",()=>{
   Reset();int calls=0;Boot.Launch=()=>{Interlocked.Increment(ref calls);throw new InvalidOperationException("before barrier");};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"pre-send exception exhaustion",120);
   Assert(calls==3&&test_sends()==0&&!Boot.sendPossible,"unsafe presend exception handling");
  });
  Case("exception after send barrier remains uncertain",()=>{
   Reset();int calls=0;Boot.Launch=()=>{Interlocked.Increment(ref calls);lock(Boot.Gate)Boot.sendPossible=true;throw new InvalidOperationException("after barrier");};Assert(Boot.StartRelay(),"start");DriveUntil(()=>calls==1,"no attempted send");Pump(15);Assert(calls==1,"exception after barrier retried");
   clock=Boot.deadline+1;Pump();Assert(Status().GetProperty("outcome").GetString()=="deadline-launch-uncertain","lost ambiguity");
  });
  Case("hung native send cannot block independent deadline or revive",()=>{
   Reset();test_block_send(1);Assert(Boot.StartRelay(),"start");DriveUntil(()=>test_sends()==1,"no blocked send");
   clock=Boot.deadline+1;var task=Task.Run(()=>Boot.Tick(IntPtr.Zero));Assert(task.Wait(1000),"deadline blocked behind native call");
   Assert(exits==1&&Boot.terminal&&Status().GetProperty("outcome").GetString()=="deadline-launch-uncertain","wrong deadline");
   test_release_send();WaitFor(()=>Boot.work==null||Boot.work.IsCompleted,"worker did not unwind");Boot.Tick(IntPtr.Zero);
   Assert(exits==1&&test_sends()==1&&Status().GetProperty("outcome").GetString()=="deadline-launch-uncertain","late completion revived relay");
  });
  Case("hung foreground observation does not defeat deadline",()=>{
   Reset();var release=new ManualResetEventSlim(false);var entered=new ManualResetEventSlim(false);Boot.Observe=()=>{entered.Set();release.Wait();return new Boot.Snapshot{Foreground=Boot.Hub,Power=0};};
   Assert(Boot.StartRelay(),"start");Boot.Tick(IntPtr.Zero);Assert(entered.Wait(1000),"observer did not enter");clock=Boot.deadline+1;
   Assert(Task.Run(()=>Boot.Tick(IntPtr.Zero)).Wait(1000),"observer stalled deadline");Assert(Status().GetProperty("outcome").GetString()=="deadline-no-launch","wrong observation timeout");release.Set();WaitFor(()=>Boot.work.IsCompleted,"observer did not complete");Boot.Tick(IntPtr.Zero);Assert(exits==1&&test_sends()==0,"late observation revived relay");
  });
  Case("timer failure is reported with real claim retained",()=>{
   Reset();test_timer_result(0);Assert(!Boot.StartRelay(),"timer failure admitted");Assert(File.Exists(Path.Combine(root,"claimed")),"claim disappeared");Assert(Status().GetProperty("outcome").GetString()=="timer-create-failed","timer failure hidden");
  });
  Case("preexisting foreign state is preserved",()=>{
   Reset();Directory.CreateDirectory(root);File.WriteAllText(Path.Combine(root,"foreign"),"original");
   Assert(!Boot.StartRelay(),"foreign root admitted");Assert(File.ReadAllText(Path.Combine(root,"foreign"))=="original", "foreign state changed");Assert(!File.Exists(Path.Combine(root,"claimed"))&&!File.Exists(Path.Combine(root,"status.json")),"created owned state in foreign root");
  });
  Case("symlink root is rejected before writing",()=>{
   Reset();string real=root+"-real";Directory.CreateDirectory(real);Directory.CreateSymbolicLink(root,real);
   Assert(!Boot.StartRelay(),"symlink root admitted");Assert(!File.Exists(Path.Combine(real,"claimed")),"wrote through symlink");Directory.Delete(root);Directory.Delete(real);
  });
  foreach(var stage in new[]{1,2,3}) Case("definite pre-send stage "+stage,()=>{
   Reset();test_fail_stage(stage,-22);Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"pre-send exhaustion",120);
   Assert(Boot.attempts==3&&test_sends()==0,"wrong stage retry/send");Assert(test_outstanding_controls()==0,"native handle leaked");
  });
  Case("foreground changes during preparation are respected",()=>{
   Reset();int reads=0;Boot.Observe=()=>Interlocked.Increment(ref reads)<3?new Boot.Snapshot{Foreground=Boot.Viewer,Power=0}:new Boot.Snapshot{Foreground="org.tizen.netflix-app",Power=0};
   Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"foreign transition not detected");Assert(test_sends()==0,"sent after foreground changed");
  });
  Case("hung pre-send native call is cancelled without later send",()=>{
   Reset();test_block_create(1);Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.attempts==1,"no attempt");
   clock=Boot.deadline+1;var t=Task.Run(()=>Boot.Tick(IntPtr.Zero));Assert(t.Wait(1000),"deadline blocked");Assert(Status().GetProperty("outcome").GetString()=="deadline-no-launch","wrong presend deadline");
   test_release_create();WaitFor(()=>Boot.work==null||Boot.work.IsCompleted,"worker did not unwind");Boot.Tick(IntPtr.Zero);Assert(test_sends()==0&&exits==1,"late presend invoked send");
  });
  Case("terminal outcome restores only the Hub-owned saved source",()=>{
   foreach(var row in new[]{("MiniHub001.Hub","vc-service","rearmed",1),("MiniHub001.Hub","tv-service","rearmed",1),("MiniHub001.Hub","isp-service","already",0),
     ("MiniHub001.Hub","hybridtv-service","unexpected-source",0),("MiniHub001.Hub",null,"unexpected-source",0),("",  "vc-service","not-owner",0),("Other.App","vc-service","not-owner",0),(null,"vc-service","not-owner",0)}) {
    Reset();if(row.Item1!=null)settings[Boot.OwnerKey]=row.Item1;if(row.Item2!=null)settings[Boot.SourceKey]=row.Item2;
    observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"no terminal");
    Assert(Status().GetProperty("rearm").GetString()==row.Item3,"rearm "+row.Item1+"/"+row.Item2+" gave "+Status().GetProperty("rearm").GetString());Assert(sets==row.Item4,"unexpected write count");
    Assert(row.Item4==0||settings[Boot.SourceKey]==Boot.QuietSource,"source not restored");Assert(settings.Count<=2&&(row.Item1==null||settings[Boot.OwnerKey]==row.Item1),"owner slot changed");
    Assert(test_sends()==0&&Status().GetProperty("outcome").GetString()=="framework-foreground-stable-physical-unknown","rearm changed outcome");
   }
  });
  Case("rearm runs for display-off and foreign outcomes without sending",()=>{
   Reset();Source(Boot.Hub,"vc-service");observed=new Boot.Snapshot{Foreground="",Power=1};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"no terminal");
   Assert(Status().GetProperty("outcome").GetString()=="inactive-display"&&Status().GetProperty("rearm").GetString()=="rearmed"&&test_sends()==0,"display-off rearm");
   Reset();Source(Boot.Hub,"vc-service");observed=new Boot.Snapshot{Foreground="org.tizen.netflix-app",Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"no terminal");
   Assert(Status().GetProperty("outcome").GetString()=="foreign-foreground"&&Status().GetProperty("rearm").GetString()=="rearmed"&&test_sends()==0,"foreign rearm");
  });
  Case("rearm failures are reported and never change the outcome",()=>{
   Reset();Source(Boot.Hub,"vc-service");setResult=-1;observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"no terminal");
   Assert(Status().GetProperty("rearm").GetString()=="set-failed"&&settings[Boot.SourceKey]=="vc-service","set failure hidden");
   Reset();Source(Boot.Hub,"vc-service");ignoreSet=true;observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"no terminal");
   Assert(Status().GetProperty("rearm").GetString()=="readback-mismatch","ignored write reported as success");
   Reset();Boot.GetSetting=_=>throw new InvalidOperationException();observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"no terminal");
   Assert(Status().GetProperty("rearm").GetString()=="error-InvalidOperationException"&&exits==1&&Status().GetProperty("outcome").GetString()=="framework-foreground-stable-physical-unknown","read exception escaped");
  });
  Case("hung settings daemon cannot hold the terminal exit",()=>{
   Reset();var release=new ManualResetEventSlim(false);Boot.GetSetting=_=>{release.Wait();return null;};observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};Assert(Boot.StartRelay(),"start");
   var done=Task.Run(()=>DriveUntil(()=>Boot.terminal,"no terminal"));Assert(done.Wait(Boot.RearmWaitMs+3000),"rearm blocked terminal");
   Assert(exits==1&&Status().GetProperty("rearm").GetString()=="timeout"&&sets==0,"hung rearm not bounded");release.Set();
  });
  Case("deadline with hung settings records the outcome first and still exits",()=>{
   Reset();var release=new ManualResetEventSlim(false);var entered=new ManualResetEventSlim(false);Boot.GetSetting=_=>{entered.Set();release.Wait();return null;};
   Assert(Boot.StartRelay(),"start");observed=new Boot.Snapshot{Foreground=null,Power=0};Pump(2);clock=Boot.deadline+1;var tick=Task.Run(()=>Boot.Tick(IntPtr.Zero));
   Assert(entered.Wait(1000),"rearm not attempted");Assert(Status().GetProperty("outcome").GetString()=="deadline-no-launch"&&exits==0,"outcome not recorded before settings wait");
   Assert(tick.Wait(Boot.RearmWaitMs+2000)&&exits==1&&Status().GetProperty("rearm").GetString()=="timeout"&&test_sends()==0,"hung settings held the deadline exit");release.Set();
  });
  Case("wake start returns from Live TV once and restores the source",()=>{
   Reset(uptime:"900 0");Source(Boot.Hub,"vc-service");observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};
   Assert(Boot.StartRelay()&&Boot.wake,"wake watch refused");Assert(sets==0,"wake start wrote before watching");
   Pump(6);Assert(!Boot.terminal&&test_sends()==0,"Hub still in front ended or launched");
   observed=new Boot.Snapshot{Foreground=Boot.Viewer,Power=0};DriveUntil(()=>test_sends()==1,"no return launch");
   Pump(6);Assert(test_sends()==1&&!Boot.terminal,"viewer still in front resent or ended");
   observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};DriveUntil(()=>Boot.terminal,"return not confirmed");
   var w=JsonDocument.Parse(File.ReadAllText(Path.Combine(Boot.DiagnosticDirectory,"wake.json"))).RootElement;
   Assert(w.GetProperty("outcome").GetString()=="framework-foreground-stable-physical-unknown"&&w.GetProperty("rearm").GetString()=="rearmed","wake record wrong");
   Assert(test_sends()==1&&settings[Boot.SourceKey]==Boot.QuietSource&&exits==1,"wake result wrong");Assert(!Directory.Exists(root),"wake start touched the boot claim");
  });
  Case("wake start leaves a retained Hub, another app and a dark panel alone",()=>{
   Func<string> outcome=()=>JsonDocument.Parse(File.ReadAllText(Path.Combine(Boot.DiagnosticDirectory,"wake.json"))).RootElement.GetProperty("outcome").GetString();
   Reset(uptime:"900 0");Source(Boot.Hub,"isp-service");observed=new Boot.Snapshot{Foreground=Boot.Hub,Power=0};Assert(Boot.StartRelay(),"start");
   Pump(10);Assert(!Boot.terminal,"ended inside the window");clock=Boot.deadline+1;Pump();
   Assert(Boot.terminal&&outcome()=="wake-no-takeover"&&test_sends()==0&&sets==0,"retained Hub handled wrongly");
   Reset(uptime:"900 0");observed=new Boot.Snapshot{Foreground="org.tizen.netflix-app",Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>Boot.terminal,"foreign not ended");
   Assert(outcome()=="foreign-foreground"&&test_sends()==0,"another app was replaced on wake");
   Reset(uptime:"900 0");observed=new Boot.Snapshot{Foreground=Boot.Viewer,Power=1};Assert(Boot.StartRelay(),"start");Pump(10);
   Assert(!Boot.terminal&&test_sends()==0,"launched or ended with the panel off");
   observed=new Boot.Snapshot{Foreground=Boot.Viewer,Power=0};DriveUntil(()=>test_sends()==1,"no launch once the panel was on");
   Reset(uptime:"900 0");observed=new Boot.Snapshot{Foreground=Boot.Viewer,Power=-1};Assert(Boot.StartRelay(),"start");Pump(10);clock=Boot.deadline+1;Pump();
   Assert(outcome()=="wake-no-takeover"&&test_sends()==0,"unknown power launched");
  });
  Case("wake start is bounded and refused on unknown firmware",()=>{
   Reset(uptime:"900 0");test_block_send(1);observed=new Boot.Snapshot{Foreground=Boot.Viewer,Power=0};Assert(Boot.StartRelay(),"start");DriveUntil(()=>test_sends()==1,"no blocked send");
   Assert(Boot.deadline-Boot.started==Boot.WakeWindow,"wake window not bounded");clock=Boot.deadline+1;Assert(Task.Run(()=>Boot.Tick(IntPtr.Zero)).Wait(1000),"wake deadline blocked");
   Assert(exits==1&&test_sends()==1,"wake deadline did not end the relay");test_release_send();
   Reset(Model.Replace("2310.0","2301.1"),"900 0");Source(Boot.Hub,"vc-service");Assert(!Boot.StartRelay()&&!Boot.wake&&sets==0&&settings[Boot.SourceKey]=="vc-service","unknown firmware started a wake watch");
   Reset(uptime:"-1 0");Source(Boot.Hub,"vc-service");Assert(!Boot.StartRelay()&&sets==0,"invalid uptime wrote a setting");
   Reset(uptime:"900 0");test_timer_result(0);Assert(!Boot.StartRelay(),"timer failure admitted");
  });
  Console.WriteLine("Production relay host scenarios passed; hardware timing, paint and input remain unverified.");
  if(Directory.Exists(root))Directory.Delete(root,true);return 0;
 }
}
