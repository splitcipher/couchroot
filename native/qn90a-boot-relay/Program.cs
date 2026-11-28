using System;
using System.Diagnostics;
using System.Collections.Generic;
using System.Collections.Concurrent;
using System.Threading;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Threading.Tasks;

// A single bounded cold-boot attempt. Framework foreground is not paint/input proof.
class Boot {
 internal const string Hub="MiniHub001.Hub", Viewer="org.tizen.tv-viewer", FirstScreen="com.samsung.tv.csfs";
 internal static string Root="/tmp/minimal-hub-boot";
 internal static string DiagnosticDirectory="/opt/usr/home/owner/apps_rw/MiniHubBoot/data";
 internal static Func<string,string> ReadFile=File.ReadAllText;
 internal static Func<bool> ArchitectureOk=()=>IntPtr.Size==4;
 internal static Func<double> Clock=()=>Stopwatch.GetTimestamp()/(double)Stopwatch.Frequency;
 internal static Action<int> Exit=Environment.Exit;
 internal static Func<Snapshot> Observe=ReadSnapshot;
 internal static Func<LaunchResult> Launch=SendLaunch;
 internal static Func<IntPtr,int> LoadingHint=AddLoadingHint;
 internal static Func<string,string> GetSetting=ReadSetting;
 internal static Func<string,string,int> SetSetting=vconf_set_str;
 internal const string SourceKey="db/boot/last_service", OwnerKey="db/was/isp_app_id", QuietSource="isp-service";
 internal const int RearmWaitMs=3000;
 internal static volatile string rearm="not-run";
 internal static readonly ConcurrentDictionary<string,double> timings=new ConcurrentDictionary<string,double>();
 internal static int beforeSnapshots,afterSnapshots;
 internal static volatile bool hintAttempted;
 // int.MinValue means not returned yet; int.MinValue+1 means hint API threw.
 internal static int hintResult=int.MinValue;
 internal static readonly object Gate=new object();
 internal static volatile bool terminal, sendPossible;
 internal static bool owned;
 internal static string boot="", outcome="entry", foreground;
 internal static double started, bootUptime, deadline, nextAttempt;
 internal static int attempts, stable;
 internal static string lastStage; internal static int? lastResult;
 internal static readonly List<object> launchHistory=new List<object>();
 internal static Task<WorkResult> work;
 internal static string workKind="";
 internal const int MaxAttempts=3;
 internal const double MaxDuration=120, PollSeconds=0.25, WakeWindow=20;
 // A start after the boot window is the firmware's "standby ended" event: watch briefly
 // for Live TV taking the foreground and return to Hub once. It never owns the boot claim.
 internal static bool wake;
 internal sealed class Snapshot { internal string Foreground; internal int Power; }
 internal sealed class LaunchResult { internal string Stage; internal int Result; internal bool Sent; internal Snapshot FinalSnapshot; }
 internal sealed class WorkResult { internal Snapshot Snapshot; internal LaunchResult Launch; internal string Error; }
 [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate bool Create(IntPtr data);
 [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void Event(IntPtr data);
 [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void Control(IntPtr control,IntPtr data);
 [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int Timer(IntPtr data);
 [StructLayout(LayoutKind.Sequential)] struct Callbacks {public Create create; public Event terminate,pause,resume;public Control control;}
 [DllImport("libcapi-appfw-application.so.0")] static extern int ui_app_main(int argc,string[] argv,ref Callbacks callbacks,IntPtr data);
 [DllImport("libglib-2.0.so.0")] static extern uint g_timeout_add(uint interval,Timer callback,IntPtr data);
 [DllImport("libdeviced.so.1")] static extern int device_power_get_state();
 [DllImport("libvconf.so.0")] static extern IntPtr vconf_get_str(string key);
 [DllImport("libvconf.so.0")] static extern int vconf_set_str(string key,string value);
 [DllImport("libc.so.6")] static extern void free(IntPtr p);
 [DllImport("libc.so.6")] static extern int chmod(string path,uint mode);
 [DllImport("libcapi-appfw-app-control.so.0")] static extern int app_control_create(out IntPtr control);
 [DllImport("libcapi-appfw-app-control.so.0")] static extern int app_control_destroy(IntPtr control);
 [DllImport("libcapi-appfw-app-control.so.0")] static extern int app_control_set_app_id(IntPtr control,string id);
 [DllImport("libcapi-appfw-app-control.so.0")] static extern int app_control_set_operation(IntPtr control,string op);
 [DllImport("libcapi-appfw-app-control.so.0")] static extern int app_control_add_extra_data(IntPtr control,string key,string value);
 [DllImport("libcapi-appfw-app-control.so.0")] static extern int app_control_send_launch_request(IntPtr control,IntPtr cb,IntPtr data);
 static readonly Timer timer=Tick;
 static int AddLoadingHint(IntPtr control)=>app_control_add_extra_data(control,"__NO_LOADING_LAUNCH","enable");
 // Fixed, bounded keys and nonblocking concurrent updates; telemetry never affects policy.
 internal static void Mark(string key) {try{timings.TryAdd(key,Stopwatch.GetTimestamp()/(double)Stopwatch.Frequency);}catch(Exception){}}
 static object[] TimingSnapshot() {var values=new List<object>();foreach(var item in timings)values.Add(new {name=item.Key,monotonic=item.Value});return values.ToArray();}
 static Snapshot Observed(string category) {
  bool after=sendPossible;int n=after?Interlocked.Increment(ref afterSnapshots):Interlocked.Increment(ref beforeSnapshots);
  string key=category+"-"+(after?"after":"before")+"-"+n;
  if(n<=4 || category!="poll")Mark(key+"-begin");
  try{return Observe();}finally{if(n<=4 || category!="poll")Mark(key+"-end");}
 }
 static string ReadSetting(string key) {
  IntPtr p=vconf_get_str(key);
  if(p==IntPtr.Zero)return null; try{return Marshal.PtrToStringAnsi(p);}finally{free(p);}
 }
 static Snapshot ReadSnapshot()=>new Snapshot{Foreground=ReadSetting("memory/appfw/current_fullscreen_appid"),Power=device_power_get_state()};
 // The firmware starts Live TV hidden on the next boot only while the saved source is
 // the Hub's registered source slot; Live TV rewrites it. Restore it, and nothing else:
 // only when Hub owns the slot and the saved value is a known TV source.
 static string RearmCore() {
  if(GetSetting(OwnerKey)!=Hub)return "not-owner";
  string current=GetSetting(SourceKey);
  if(current==QuietSource)return "already";
  if(current!="vc-service" && current!="tv-service")return "unexpected-source";
  if(SetSetting(SourceKey,QuietSource)!=0)return "set-failed";
  return GetSetting(SourceKey)==QuietSource?"rearmed":"readback-mismatch";
 }
 // Best effort for the next boot. Bounded off-thread so a slow settings daemon cannot
 // hold the relay; it never participates in launch, claim or deadline decisions.
 internal static void Rearm() {
  try {
   var task=Task.Run(()=>{try{return RearmCore();}catch(Exception e){return "error-"+e.GetType().Name;}});
   rearm=task.Wait(RearmWaitMs)?task.Result:"timeout";
  } catch(Exception e){rearm="error-"+e.GetType().Name;}
 }
 static LaunchResult SendLaunch() {
  string attempt="attempt-"+attempts+"-";Mark(attempt+"prepare-begin");IntPtr control; int rc=app_control_create(out control);
  if(rc!=0)return new LaunchResult{Stage="create",Result=rc};
  try {
   rc=app_control_set_app_id(control,Hub); if(rc!=0)return new LaunchResult{Stage="set-app-id",Result=rc};
   rc=app_control_set_operation(control,"http://tizen.org/appcontrol/operation/default");
   if(rc!=0)return new LaunchResult{Stage="set-operation",Result=rc};
   Mark(attempt+"hint-begin");hintAttempted=true;try{Interlocked.Exchange(ref hintResult,LoadingHint(control));}catch(Exception){Interlocked.Exchange(ref hintResult,int.MinValue+1);}Mark(attempt+"hint-end");
   Mark(attempt+"prepare-end");
   var final=Observed("final"); if(!Safe(final))return new LaunchResult{Stage="final-snapshot-denied",FinalSnapshot=final};
   lock(Gate) { if(terminal || Clock()>=deadline)return new LaunchResult{Stage="cancelled-before-send",FinalSnapshot=final}; sendPossible=true; }
   Mark("send-begin");rc=app_control_send_launch_request(control,IntPtr.Zero,IntPtr.Zero);Mark("send-return");
   return new LaunchResult{Stage="send",Result=rc,Sent=true,FinalSnapshot=final};
  } finally {Mark(attempt+"destroy-begin");try{app_control_destroy(control);}finally{Mark(attempt+"destroy-end");}}
 }
 internal static bool IdentityOk(string text) {
  bool model=false,version=false; int versions=0,models=0;
  foreach(string raw in text.Split('\n')) {string line=raw.Trim(); if(line.StartsWith("Version=",StringComparison.Ordinal)){versions++;version=line=="Version=T-NKM2AKUC-2310.0;";} if(line.StartsWith("Model=",StringComparison.Ordinal)){models++;model=line=="Model=T-NKM2AKUC;";}}
  return model&&version&&versions==1&&models==1;
 }
 // Diagnostics never participate in launch or claim decisions. Do not read an existing record.
 internal static void Entry(string stage,string reason=null) {
  string temp=null;
  try {
   temp=Path.Combine(DiagnosticDirectory,".entry-"+Guid.NewGuid().ToString("N")+".tmp");
   string diagnosticBoot=null; double? diagnosticUptime=null;
   try {var value=ReadFile("/proc/sys/kernel/random/boot_id").Trim();if(Guid.TryParseExact(value,"D",out _))diagnosticBoot=value;}catch(Exception){}
   try {var value=double.Parse(ReadFile("/proc/uptime").Split(' ')[0],CultureInfo.InvariantCulture);if(!double.IsNaN(value)&&!double.IsInfinity(value)&&value>=0)diagnosticUptime=value;}catch(Exception){}
   var data=new {schema=1,stage,reason,rearm=(string)rearm,pid=Process.GetCurrentProcess().Id,boot=diagnosticBoot,uptime=diagnosticUptime};
   using(var f=new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
   using(var w=new StreamWriter(f))w.Write(JsonSerializer.Serialize(data));
   File.Move(temp,Path.Combine(DiagnosticDirectory,"entry.json"),true);temp=null;
  } catch(Exception) {} finally {if(temp!=null)try{File.Delete(temp);}catch(Exception){}}
 }
 static void Status(string value) {
  outcome=value; if(!owned && !wake)return;
  try {var data=new {schema=2,boot,outcome,elapsed=Clock()-started,bootUptime,foreground,attempts,stable,sendPossible,workKind,lastStage,lastResult,launchHistory,hintAttempted,hintResult=Interlocked.CompareExchange(ref hintResult,0,0),rearm=(string)rearm,timings=TimingSnapshot(),physical_ready="unknown",meaning="framework foreground is not proof of rendered or interactive Hub"};
   string folder=wake?DiagnosticDirectory:Root, name=wake?"wake":"status";
   string temp=Path.Combine(folder,name+".new");File.WriteAllText(temp,JsonSerializer.Serialize(data));File.Move(temp,Path.Combine(folder,name+".json"),true);
  } catch(Exception e){Console.Error.WriteLine("relay status unavailable: "+e.GetType().Name);}
 }
 internal static int End(string value) {
  lock(Gate){if(terminal)return 0;terminal=true;}
  // Record the outcome before the bounded settings call, then again with its result.
  Mark("terminal");Status(value);Rearm();Status(value); Entry("terminal",value); Exit(0);return 0;
 }
 internal static bool StartRelay() {
  try {
   if(!ArchitectureOk()){Entry("refused","architecture");return false;}
   if(!IdentityOk(ReadFile("/etc/prd_info.ini"))){Entry("refused","identity");Console.Error.WriteLine("relay identity refused");return false;}
   boot=ReadFile("/proc/sys/kernel/random/boot_id").Trim();
   if(!Guid.TryParseExact(boot,"D",out _)){boot="";Entry("refused","boot-id");return false;}
   string up=ReadFile("/proc/uptime").Split(' ')[0];bootUptime=double.Parse(up,CultureInfo.InvariantCulture);
   if(double.IsNaN(bootUptime)||double.IsInfinity(bootUptime)||bootUptime<0){Entry("refused","uptime");return false;}
   if(bootUptime>=MaxDuration) {
    wake=true;started=Clock();Mark("wake");deadline=started+WakeWindow;Status("wake-watching");Entry("wake-watch");
    if(g_timeout_add(250,timer,IntPtr.Zero)==0){End("timer-create-failed");return false;}return true;
   }
   if(Directory.Exists(Root)&&(File.GetAttributes(Root)&FileAttributes.ReparsePoint)!=0){Entry("refused","root-symlink");return false;}
   bool existed=Directory.Exists(Root);Directory.CreateDirectory(Root);
   if((File.GetAttributes(Root)&FileAttributes.ReparsePoint)!=0){Entry("refused","root-symlink");return false;}
   if(existed)foreach(var ignored in Directory.EnumerateFileSystemEntries(Root)){Entry("refused","existing-state");Console.Error.WriteLine("relay existing state or claim; refusing");return false;}
   if(!existed && chmod(Root,448)!=0){Entry("refused","chmod");return false;}
   try{using(var claim=new FileStream(Path.Combine(Root,"claimed"),FileMode.CreateNew,FileAccess.Write,FileShare.None)) {}}catch(IOException){Entry("refused","claim-unavailable");Console.Error.WriteLine("relay claim already exists; refusing");return false;}
   owned=true;started=Clock();Mark("claim");deadline=started+MaxDuration-bootUptime;Status("waiting");
   if(g_timeout_add(250,timer,IntPtr.Zero)==0){End("timer-create-failed");return false;}return true;
  } catch(Exception e){Entry("refused","exception-"+e.GetType().Name);Console.Error.WriteLine("relay entry refused: "+e.GetType().Name);if(owned)End("entry-error");return false;}
 }
 static bool CreateRelay(IntPtr unused){Entry("create-callback");return StartRelay();}
 static bool Safe(Snapshot x)=>x!=null && x.Power==0 && x.Foreground!=null && (x.Foreground==""||x.Foreground==Viewer||x.Foreground==FirstScreen);
 static void QueueSnapshot() {workKind="snapshot";work=Task.Run(()=>{try{return new WorkResult{Snapshot=Observed("poll")};}catch(Exception e){return new WorkResult{Error=e.GetType().Name};}});}
 static void QueueLaunch() {
  workKind="launch";attempts++;
  work=Task.Run(()=>{try {var snap=Observed("recheck"); if(!Safe(snap))return new WorkResult{Snapshot=snap};
   lock(Gate){if(terminal || Clock()>=deadline)return new WorkResult{Snapshot=snap,Error="cancelled"};}
   var sent=Launch();return new WorkResult{Snapshot=sent.FinalSnapshot ?? snap,Launch=sent};
  }catch(Exception e){return new WorkResult{Error=e.GetType().Name};}});
 }
 internal static int Tick(IntPtr unused) {
  try{return TickCore();}catch(Exception e){Console.Error.WriteLine("relay observer error: "+e.GetType().Name);return End("observer-error");}
 }
 static int TickCore() {
  if(terminal)return 0; Mark("first-tick");double now=Clock();
  if(now>=deadline)return End(sendPossible?"deadline-launch-uncertain":wake?"wake-no-takeover":"deadline-no-launch");
  if(work!=null && !work.IsCompleted)return 1;
  if(work!=null) {
   WorkResult r=work.Result;string kind=workKind;work=null;workKind="";
   if(r.Error!=null || r.Snapshot==null)stable=0;
   if(r.Error!=null){if(kind=="launch" && sendPossible){Status("launch-result-uncertain");}else {Status("worker-error-"+r.Error);nextAttempt=now+1;} }
   if(r.Snapshot!=null) {
    foreground=r.Snapshot.Foreground;
    // The panel may still be coming up when a wake start is delivered: keep watching.
    if(r.Snapshot.Power>0 && !wake)return End("inactive-display");
    if(foreground!=null && foreground!="" && foreground!=Hub && foreground!=Viewer && foreground!=FirstScreen)return End("foreign-foreground");
    // On wake Hub is usually still in front until the firmware activates Live TV over it.
    if(wake && !sendPossible)stable=0;
    else if(r.Snapshot.Power==0 && foreground==Hub){if(++stable==1)Mark("hub-first");else {Mark("hub-second");return End("framework-foreground-stable-physical-unknown");}} else stable=0;
   }
   if(kind=="launch" && r.Launch==null){lastStage=r.Error ?? "snapshot-denied";lastResult=null;launchHistory.Add(new {attempt=attempts,stage=lastStage,result=lastResult,sent=sendPossible});}
   if(kind=="launch" && r.Launch!=null){lastStage=r.Launch.Stage;lastResult=r.Launch.Result;launchHistory.Add(new {attempt=attempts,stage=lastStage,result=lastResult,sent=r.Launch.Sent});Status(r.Launch.Sent?(r.Launch.Result==0?"launch-request-accepted":"launch-result-uncertain"):"pre-send-"+r.Launch.Stage);if(!r.Launch.Sent)nextAttempt=now+1;}
   if(kind=="snapshot" && Safe(r.Snapshot) && !sendPossible && now>=nextAttempt){if(attempts>=MaxAttempts)return End("pre-send-attempts-exhausted");QueueLaunch();return 1;}
  }
  QueueSnapshot();return 1;
 }
 static int Main(string[] args) {
  Entry("main");
  var c=new Callbacks{create=CreateRelay,terminate=_=>{},pause=_=>{},resume=_=>{},control=(_,__)=>{}};
  var a=new string[args.Length+1];a[0]="";args.CopyTo(a,1);int rc=ui_app_main(a.Length,a,ref c,IntPtr.Zero);GC.KeepAlive(c);GC.KeepAlive(timer);return rc;
 }
}
