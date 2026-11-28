import copy
import json
from pathlib import Path
import sqlite3
import unittest
from tvsetup.common import Refused, sha
from tvsetup.config import profile as saved_profile, resolve
from tvsetup.planner import (plan, hub_sources, HOME_DESIRED, AIRPLAY_RULES, BOOT_RULE, WAKE_RULE,
                            CACHE_PATCHED,CACHE_TABLE,DIAGNOSTIC,SPLASH_NATIVE,SPLASH_RESOURCE,
                            RENDERER,EMPTY,HUB,source_revision,component_revision,artifact_group,MANAGED)
from tvsetup.transport import CACHE,SAVER,STOCK,PREFS,TABLES,decode_rows,decode_native_startup_owner,managed_guard
from tvsetup.operations import route_sql

# Literal accepted-source fixtures. The boot revision intentionally changes for
# the bounded 2310 handoff; other relocated components retain their old bytes.
LEGACY_BOOT_SOURCE = '7be3e40794665fb0f332273de4d8c803629654f261f4a4da1589eca5d73c7ed9'
FIXTURE_SOURCES = {
    'boot': '3e90945eb79758502cb10b7e1d8a57e93cbbd72e4cefb56c832eb56a00321e07',
    'service': '83f1f2be6e4a5c1fffe16d0db711c58df0d102537f1a3797b124e8da8fb0bf66',
    'helper': 'c4ffa367ed27d65ab674439998c29942132a24f0de7c06464b83c2bb4aa2db0e',
    'saver': '1a978ab85dfc8f2d61b1f382498c7472436d7dea678c858e52dadc41106baee3',
}

def profile(device):
    result = saved_profile(device)
    result['source_hashes'].update(FIXTURE_SOURCES)
    return result


def accepted(device):
    p=profile(device)
    state=dict(device=device,boot='a-boot',uptime=100,files={},packages=[],apps=[],dependencies=[],catalog=[],package_files={},
               settings={'db/appfw/home_appid':HUB,'db/menu/smart_hub/ontvsetting/auto_start':1,'db/sdk/develop/ip':'127.0.0.1'},
               preferences={'schema':1,'enabled':True,'endpoint':'https://192.0.2.20:20490/v1/devices/'+device},
               home_operation=[['http://tizen.org/appcontrol/operation/main','NULL','NULL',HUB]],telemetry_status='',boot_status='')
    def pkg(id):state['packages'].append([id,*MANAGED[id],'0.4.1','true','false','false','false'])
    pkg('MiniHub001')
    state['files'].update({'/opt/usr/apps/MiniHub001/res/wgt/'+n:sha(data) for n,data in hub_sources(device).items()})
    state['files'][PREFS]=sha(json.dumps(state['preferences']).encode())
    if device=='qn90a':
        for id in ('MiniSave01','MiniHubBoot'):pkg(id)
        state.update(key_filter=[HOME_DESIRED],managed_app=[[HUB,None,None],['MiniHubBoot.Start',None,None]],task_filter=AIRPLAY_RULES+[BOOT_RULE,WAKE_RULE])
        from tvsetup.common import REPO
        state['files'].update({'/opt/usr/apps/MiniSave01/res/wgt/'+n:sha((REPO/'native/qn90a-screensaver/web'/n).read_bytes()) for n in ('index.html','saver.js','icon.png')})
        state['files'].update({'/opt/usr/apps/MiniSave01/res/wgt/'+n:h for n,h in p['saver_generated'].items()})
        state['files'].update({'/opt/usr/apps/MiniHubBoot/bin/'+n:h for n,h in p['boot_artifacts'].items()})
        state['files']['/opt/etc/parseinfo.sh']=DIAGNOSTIC
        state['native_startup_owner']={'LoadState':'not-found','ActiveState':'inactive'}
        root='/opt/usr/home/owner/apps_rw/MiniTelemetry/data'
    else:
        state['files'].update({CACHE:CACHE_PATCHED,CACHE+'.table':CACHE_TABLE,'/opt/etc/parseinfo.sh':DIAGNOSTIC,STOCK:RENDERER,
                              '/usr/bin/boot_splashscreen':SPLASH_NATIVE,'/usr/apps/com.samsung.tv.csfs/shared/res/homeloading.edj':SPLASH_RESOURCE,
                              SAVER+'/Boot.dll':p['helper_sha256'],SAVER+'/Boot.runtimeconfig.json':sha(b'runtime'),SAVER+'/Boot.deps.json':sha(b'deps'),
                              SAVER+'/libgl-demo-app.so':RENDERER,SAVER+'/enabled':EMPTY,'/opt/minimal-splash/enabled':EMPTY,
                              '/opt/minimal-telemetry/Telemetry.dll':p['collector_sha256']})
    pkg('MiniTelemetry')
    state['files'].update({'/opt/usr/apps/MiniTelemetry/bin/'+n:h for n,h in p['service_artifacts'].items()})
    root='/opt/usr/home/owner/apps_rw/MiniTelemetry/data'
    state['files'].update({root+'/config.json':sha(b'private'),root+'/enabled':EMPTY})
    state['developer_host'] = state['settings']['db/sdk/develop/ip']
    return copy.deepcopy(state)


class PlannerTests(unittest.TestCase):
    def test_component_revisions_match_accepted_literals(self):
        self.assertEqual({kind: component_revision(kind) for kind in FIXTURE_SOURCES}, FIXTURE_SOURCES)
        self.assertEqual(saved_profile('qn90a')['source_hashes']['saver'], FIXTURE_SOURCES['saver'])

    def test_legacy_ledger_updates_boot_and_preserves_other_accepted_bytes(self):
        for device in ('qn90a', 's90d'):
            with self.subTest(device=device):
                state = accepted(device)
                paths = {path: artifact_group(path) for path in state['files'] if artifact_group(path)}
                # Main recorded these accepted bytes with the historical revisions.
                # Deliberately differ from profile bytes so losing the ledger matters.
                overrides = {path: sha(('accepted-on-main:' + path).encode()) for path in paths
                             if paths[path] != 'service'}
                state['files'].update(overrides)
                ledger = dict(files=overrides, artifact_sources={path: FIXTURE_SOURCES[kind]
                              for path, kind in paths.items()})
                for path, kind in paths.items():
                    if kind == 'boot':
                        ledger['artifact_sources'][path] = LEGACY_BOOT_SOURCE
                result = plan(profile(device), resolve(device), state, ledger)
                if device == 'qn90a':
                    self.assertEqual([(a.component, a.kind) for a in result.actions], [('startup', 'package')])
                    self.assertEqual(result.actions[0].options['artifact'], 'boot')
                else:
                    self.assertEqual(result.actions, [])
                self.assertEqual(result.issues, [])
                self.assertTrue(all(value == 'already correct' for name, value in result.states.items()
                                    if name != 'startup' or device != 'qn90a'))

    def test_accepted_both_are_idempotent(self):
        for d in ('qn90a','s90d'):
            p=plan(profile(d),resolve(d),accepted(d))
            self.assertEqual(p.actions,[]);self.assertEqual(p.issues,[])

    def test_boot_rule_only_installation_gains_the_wake_rule(self):
        state=accepted('qn90a');state['task_filter']=[r for r in state['task_filter'] if r!=WAKE_RULE]
        p=plan(profile('qn90a'),resolve('qn90a',overrides={'components':['startup'],'exclude':[]}),state)
        self.assertEqual(p.issues,[])
        self.assertEqual([(a.kind,a.before,a.after) for a in p.actions],[('routes',[BOOT_RULE],sorted([BOOT_RULE,WAKE_RULE],key=str))])
        state['task_filter'].append(['MiniHubBoot.Start','context:standby','enable','launch','package:MiniHubBoot.Start',None,None])
        self.assertTrue(plan(profile('qn90a'),resolve('qn90a',overrides={'components':['startup'],'exclude':[]}),state).issues)

    def test_cli_precedence_and_preserve(self):
        pkg=next(iter(profile('qn90a')['cleanup']))
        c=resolve('qn90a',{'telemetry_enabled':False,'keep':[pkg]}, {'telemetry_enabled':True}, {'telemetry_enabled':False,'remove':[pkg]})
        self.assertFalse(c['telemetry_enabled']);self.assertNotIn(pkg,c['keep']);self.assertEqual(c['remove'],[pkg])
        s=accepted('qn90a');s['preferences']['enabled']=False;s['preferences']['extra']='preserve'
        self.assertEqual(plan(profile('qn90a'),resolve('qn90a'),s).actions,[])

    def test_identity_and_protected_overrides_rejected(self):
        for option in ({'firmware':'anything'},{'host':'1.2.3.4'},{'remove':['com.samsung.tv.csfs']},{'artifacts':{'cache':'x'}}):
            with self.assertRaises(Refused):resolve('qn90a',overrides=option)
        for url in ('http://192.0.2.20/v1/devices/qn90a','https://a/v1/devices/s90d','https://user:pass@a/v1/devices/qn90a','https://a/v1/devices/qn90a?token=x'):
            with self.assertRaises(Refused):resolve('qn90a',overrides={'endpoint':url})

    def test_cleanup_is_reviewed_identity_version_and_dependencies(self):
        d='qn90a';p=profile(d);pkg=next(iter(p['cleanup']));entry=p['cleanup'][pkg]
        s=accepted(d);row=[pkg,entry['app'],entry['type'],entry['reviewed_version'],'true','false','false','false']
        s['packages'].append(row);s['apps'].append([entry['app'],pkg]);s['catalog'].append([pkg,entry['app'],'1','0','0','3','1','0'])
        self.assertEqual([a.kind for a in plan(p,resolve(d),s).actions],['uninstall'])
        for field in (1,2,3,4,5,6,7):
            changed=copy.deepcopy(s);changed['packages'][-1][field]='changed'
            self.assertTrue(plan(p,resolve(d),changed).issues)
        s['dependencies']=[['dependent',pkg]]
        self.assertTrue(plan(p,resolve(d),s).issues)

    def test_qn90a_cleanup_pins_match_reinstalled_versions_and_native_runner(self):
        import re
        qn = profile('qn90a')['cleanup']
        s90d = profile('s90d')['cleanup']
        self.assertEqual(qn['GHI3a0zMSx']['reviewed_version'], '4.55.962')
        self.assertEqual(qn['LImG0QPABV']['reviewed_version'], '2.2.18')
        # S90D pins remain untouched.
        self.assertEqual(s90d['LImG0QPABV']['reviewed_version'], '2.2.17')
        self.assertEqual(s90d['GHI3a0zMSx']['reviewed_version'], '4.70.698')
        # Planner accepts updated versions and refuses superseded pins on QN90A.
        p = profile('qn90a')
        for pkg, good, old in (('GHI3a0zMSx', '4.55.962', '4.55.698'), ('LImG0QPABV', '2.2.18', '2.2.17')):
            entry = qn[pkg]
            for ver, expect_ok in ((good, True), (old, False)):
                s = accepted('qn90a')
                s['packages'].append([pkg, entry['app'], entry['type'], ver, 'true', 'false', 'false', 'false'])
                s['apps'].append([entry['app'], pkg])
                s['catalog'].append([pkg, entry['app'], '1', '0', '0', '3', '1', '0'])
                planned = plan(p, resolve('qn90a', overrides={'components': ['cleanup'], 'remove': [pkg]}), s)
                if expect_ok:
                    self.assertEqual([a.kind for a in planned.actions], ['uninstall'])
                    self.assertFalse(planned.issues)
                else:
                    self.assertEqual(planned.actions, [])
                    self.assertTrue(planned.issues)
        # Native QN90A cleanup runner Program.cs stays in lockstep with qn90a.json (including 0..9 macro order).
        cs = (Path(__file__).resolve().parents[1] / 'native/qn90a-app-cleanup/Program.cs').read_text()
        triples = re.findall(
            r'#(?:el)?if HOME_CLEANUP_(\d+)\s+const string App = "([^"]+)";\s*const string ReviewedVersion = "([^"]+)";',
            cs,
        )
        expected_triples = [
            (str(i), entry['app'], entry['reviewed_version'])
            for i, entry in enumerate(qn.values())
        ]
        self.assertEqual(triples, expected_triples)

    def test_partial_cleanup_is_not_retried(self):
        s=accepted('qn90a');pkg=next(iter(profile('qn90a')['cleanup']))
        s['package_files'][pkg]=True
        p=plan(profile('qn90a'),resolve('qn90a'),s)
        self.assertEqual(p.states['cleanup'],'partially applied');self.assertFalse(p.actions)

    def test_remove_subset_and_keep(self):
        c=resolve('s90d',overrides={'remove':[]})
        self.assertEqual(c['remove'],[])
        c=resolve('s90d',overrides={'keep':['com.microsoft.copilot']})
        self.assertNotIn('com.microsoft.copilot',c['remove'])

    def test_qn_never_uses_s90d_cache_or_memory_patches(self):
        s=accepted('qn90a');s['packages']=[];s['files']={};s.update(key_filter=[],managed_app=[],task_filter=[])
        p=plan(profile('qn90a'),resolve('qn90a'),s)
        self.assertFalse(any(a.kind=='cache' for a in p.actions))
        self.assertFalse(any('minimal-saver' in str(a.options) for a in p.actions))
        self.assertNotIn('memory', [a.kind for a in p.actions])

    def test_excluded_dependencies_require_live_install(self):
        s=accepted('qn90a');s['packages']=[r for r in s['packages'] if r[0]!='MiniHub001']
        p=plan(profile('qn90a'),resolve('qn90a',overrides={'components':['startup']}),s)
        self.assertTrue(any('Requires hub' in e for e in p.issues))

    def test_model_protections_and_unknown_bytes(self):
        s=accepted('s90d');s['files'][CACHE]='a'*64
        p=plan(profile('s90d'),resolve('s90d'),s)
        self.assertEqual(p.states['startup'],'unsupported');self.assertTrue(p.issues)
        self.assertIn(profile('qn90a')['host_sha256'],managed_guard(profile('qn90a')))
        self.assertNotIn(profile('s90d')['host_sha256'],managed_guard(profile('qn90a')))

    def test_signer_update_ledger_makes_reapply_noop(self):
        s=accepted('s90d');path=SAVER+'/Boot.dll';s['files'][path]='b'*64
        ledger=dict(source_revision=source_revision(),files={path:'b'*64},artifact_sources={path:component_revision('helper')})
        self.assertFalse(plan(profile('s90d'),resolve('s90d'),s,ledger).actions)

    def test_managed_package_protection_cannot_be_bypassed(self):
        s=accepted('qn90a');s['packages'][0][-1]='true'
        p=plan(profile('qn90a'),resolve('qn90a'),s)
        self.assertEqual(p.states['hub'],'unsupported')
        self.assertFalse(any(a.options.get('package')=='MiniHub001' for a in p.actions))

    def test_changed_native_source_requires_update(self):
        from unittest.mock import patch
        real=component_revision
        with patch('tvsetup.planner.component_revision',side_effect=lambda kind:'changed' if kind=='boot' else real(kind)):
            p=plan(profile('qn90a'),resolve('qn90a'),accepted('qn90a'))
        self.assertTrue(any(a.kind=='package' and a.options['package']=='MiniHubBoot' for a in p.actions))

    def test_startup_refuses_native_or_unknown_hook_without_touching_it(self):
        for value in ('6118029d6aa01d6af309dc4d4aa8132694fb32228cf896bcf64799551836cda2', 'a'*64, None, 'SYMLINK', 'UNREADABLE'):
            state=accepted('qn90a'); state['files']['/opt/etc/parseinfo.sh']=value
            proposal=plan(profile('qn90a'),resolve('qn90a',overrides={'components':['startup']}),state)
            self.assertEqual(proposal.states['startup'],'unsupported')
            self.assertTrue(any('enrolled migration/recovery journal' in issue for issue in proposal.issues))
            self.assertFalse(any(a.component=='startup' for a in proposal.actions))

    def test_startup_refuses_active_or_unobservable_native_unit(self):
        for owner in (None, {'LoadState':'loaded','ActiveState':'active'}, {'LoadState':'loaded','ActiveState':'inactive'}, {'LoadState':'not-found','ActiveState':'unknown'}):
            state=accepted('qn90a');state['native_startup_owner']=owner
            proposal=plan(profile('qn90a'),resolve('qn90a',overrides={'components':['startup']}),state)
            self.assertEqual(proposal.states['startup'],'unsupported')
            self.assertFalse(any(a.component=='startup' for a in proposal.actions))

    def test_unknown_startup_owner_does_not_block_unselected_components(self):
        state=accepted('qn90a');state['files']['/opt/etc/parseinfo.sh']='a'*64;state['native_startup_owner']=None
        proposal=plan(profile('qn90a'),resolve('qn90a',overrides={'components':['home']}),state)
        self.assertFalse(any(issue.startswith('startup:') for issue in proposal.issues))

    def test_known_clean_hook_allows_signed_startup_planning(self):
        state=accepted('qn90a'); state['packages']=[x for x in state['packages'] if x[0]!='MiniHubBoot']
        for name in profile('qn90a')['boot_artifacts']: state['files']['/opt/usr/apps/MiniHubBoot/bin/'+name]=None
        proposal=plan(profile('qn90a'),resolve('qn90a',overrides={'components':['startup']}),state)
        self.assertFalse(proposal.issues)
        self.assertTrue(any(a.component=='startup' and a.kind=='package' for a in proposal.actions))

    def test_reviewed_dispatcher_requires_each_exact_payload_and_no_native_owner(self):
        from tvsetup.qn90a_dispatch import render_hook, render_dispatch, VENDOR_SHA256
        reviewed={'/opt/etc/parseinfo.sh':sha(render_hook().encode()),
                  '/opt/couchroot-signed-handoff/dispatch.sh':sha(render_dispatch().encode()),
                  '/opt/couchroot-signed-handoff/vendor-parseinfo.sh':VENDOR_SHA256}
        state=accepted('qn90a');state['files'].update(reviewed)
        state['packages']=[x for x in state['packages'] if x[0]!='MiniHubBoot']
        for name in profile('qn90a')['boot_artifacts']: state['files']['/opt/usr/apps/MiniHubBoot/bin/'+name]=None
        choices=resolve('qn90a',overrides={'components':['startup']})
        proposal=plan(profile('qn90a'),choices,state)
        self.assertFalse(proposal.issues)
        self.assertTrue(any(a.kind=='package' and a.options.get('package')=='MiniHubBoot' for a in proposal.actions))
        for path in reviewed:
            for value in (None,'UNREADABLE','SYMLINK','a'*64):
                damaged=copy.deepcopy(state);damaged['files'][path]=value
                result=plan(profile('qn90a'),choices,damaged)
                self.assertEqual(result.states['startup'],'unsupported', (path,value))
                self.assertFalse(any(a.component=='startup' for a in result.actions))
        state['native_startup_owner']={'LoadState':'loaded','ActiveState':'inactive'}
        self.assertEqual(plan(profile('qn90a'),choices,state).states['startup'],'unsupported')

    def test_native_owner_probe_requires_exact_properties(self):
        self.assertEqual(decode_native_startup_owner('LoadState=not-found\nActiveState=inactive'), {'LoadState':'not-found','ActiveState':'inactive'})
        for text in ('', 'UNKNOWN', 'LoadState=not-found', 'LoadState=not-found\nActiveState=inactive\nextra', 'LoadState=not-found\nLoadState=not-found'):
            self.assertIsNone(decode_native_startup_owner(text))

    def test_hex_rows_and_nulls(self):
        self.assertEqual(decode_rows('610A627C|-|\n'),[['a\nb|',None,'']])

    def test_routing_compare_and_swap_and_inverse(self):
        from tvsetup.planner import Action,HOME_STOCK
        db=sqlite3.connect(':memory:');self.addCleanup(db.close);cols=TABLES['key_filter'][2]
        db.execute('CREATE TABLE key_filter('+','.join(c+' TEXT' for c in cols)+')')
        original=HOME_STOCK
        db.execute('INSERT INTO key_filter VALUES('+','.join('?' for _ in cols)+')',original);db.commit()
        a=Action('a','home','routes',[original],[HOME_DESIRED],dict(table='key_filter',scope='home'))
        db.executescript(route_sql(a));self.assertEqual(list(db.execute('SELECT * FROM key_filter')),[tuple(HOME_DESIRED)])
        with self.assertRaises(sqlite3.IntegrityError):db.executescript(route_sql(a))
        db.rollback();db.executescript(route_sql(a,True))
        self.assertEqual(list(db.execute('SELECT * FROM key_filter')),[tuple(original)])

    def test_hub_sources_injects_profile_metadata_only_for_qn90a(self):
        import xml.etree.ElementTree as ET
        from tvsetup.common import REPO
        from tvsetup.planner import hub_sources
        qn_profile, s90_profile = profile('qn90a'), profile('s90d')
        self.assertEqual(qn_profile.get('hub_metadata'), {'http://samsung.com/tv/metadata/D2TV': 'ISPBound'})
        self.assertNotIn('hub_metadata', s90_profile)

        ns = {'t': 'http://tizen.org/ns/widgets'}
        qn_xml = ET.fromstring(hub_sources('qn90a')['config.xml'])
        qn_meta = {el.get('key'): el.get('value') for el in qn_xml.findall('t:metadata', ns)}
        self.assertEqual(qn_meta.get('http://samsung.com/tv/metadata/D2TV'), 'ISPBound')
        self.assertEqual(qn_meta.get('http://samsung.com/tv/metadata/use.network'), 'false')

        shared_config = (REPO / 'web/config.xml').read_bytes()
        self.assertEqual(hub_sources('s90d')['config.xml'], shared_config)
        self.assertEqual(hub_sources(None)['config.xml'], shared_config)
        s90_xml = ET.fromstring(hub_sources('s90d')['config.xml'])
        s90_meta = {el.get('key'): el.get('value') for el in s90_xml.findall('t:metadata', ns)}
        self.assertNotIn('http://samsung.com/tv/metadata/D2TV', s90_meta)

    def test_find_recovery_package_and_override_respect_qn90a_hub_metadata(self):
        import os, tempfile, zipfile
        from pathlib import Path
        from unittest.mock import patch
        from tvsetup.artifacts import Builder
        from tvsetup.common import Refused
        from tvsetup.operations import Driver
        from tvsetup.planner import Action, hub_sources
        import xml.etree.ElementTree as ET

        def make_wgt(path, members):
            with zipfile.ZipFile(path, 'w') as z:
                for n, data in members.items():
                    z.writestr(n, data)

        def fake_verify(path, prof, pkg):
            with zipfile.ZipFile(path) as z:
                members = {n: z.read(n) for n in z.namelist()}
            return members, ET.fromstring(members['config.xml']).get('version')

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            runtime = {k: v for k, v in hub_sources('s90d').items() if k != 'config.xml'}
            cfg_plain = hub_sources('s90d')['config.xml'].replace(b'version="0.5.0"', b'version="0.5.2"')
            cfg_d2tv = hub_sources('s90d')['config.xml'].replace(b'version="0.5.0"', b'version="0.5.3"').replace(
                b'</widget>', b'  <tizen:metadata key="http://samsung.com/tv/metadata/D2TV" value="ISPBound"/>\n</widget>'
            )
            wgt_plain = base / 'a-0.5.3-plain.wgt'
            wgt_d2tv = base / 'z-0.5.3.wgt'
            cfg_plain_same_ver = hub_sources('s90d')['config.xml'].replace(b'version="0.5.0"', b'version="0.5.3"')
            make_wgt(wgt_plain, {**runtime, 'config.xml': cfg_plain_same_ver})
            make_wgt(wgt_d2tv, {**runtime, 'config.xml': cfg_d2tv})

            before = {'/opt/usr/apps/MiniHub001/res/wgt/' + k: sha(v) for k, v in runtime.items()}
            action = Action(
                '001-hub', 'hub', 'package', before, before,
                dict(
                    artifact='hub', package='MiniHub001',
                    previous_version='0.5.3', previous_config_sha256=sha(cfg_d2tv),
                ),
            )
            driver = Driver(None, profile('qn90a'), {}, base / 'run')
            with patch.dict(os.environ, {'TV_SETUP_RECOVERY_DIR': str(base)}), \
                 patch('tvsetup.operations.verify_package', side_effect=fake_verify):
                chosen = driver.find_recovery_package(action)
                self.assertEqual(chosen, wgt_d2tv)

            # plan() records previous_config_sha256 for Hub updates.
            st = accepted('qn90a')
            st['files']['/opt/usr/apps/MiniHub001/res/wgt/style.css'] = '0' * 64
            st['files']['/opt/usr/apps/MiniHub001/res/wgt/config.xml'] = sha(cfg_d2tv)
            hub_action = next(a for a in plan(profile('qn90a'), resolve('qn90a', overrides={'components': ['hub']}), st).actions if a.component == 'hub')
            self.assertEqual(hub_action.options.get('previous_config_sha256'), sha(cfg_d2tv))

            # Override package for QN90A Hub without D2TV metadata must be refused; with D2TV accepted.
            override_wgt = base / 'override-0.5.4.wgt'
            cfg_override_plain = hub_sources('s90d')['config.xml'].replace(b'version="0.5.0"', b'version="0.5.4"')
            make_wgt(override_wgt, {**runtime, 'config.xml': cfg_override_plain})
            trust = {**profile('qn90a'), 'signing_profile': 'fixture', 'author_cert_sha256': 'a' * 64, 'distributor_cert_sha256': 'b' * 64}
            builder = Builder(trust, {'artifacts': {'hub': str(override_wgt)}}, base / 'build')
            with patch('tvsetup.artifacts.verify_package', side_effect=fake_verify):
                with self.assertRaisesRegex(Refused, 'metadata'):
                    builder.package(action)

            override_ok = base / 'override-0.5.4-d2tv.wgt'
            cfg_override_d2tv = cfg_override_plain.replace(
                b'</widget>', b'  <tizen:metadata key="http://samsung.com/tv/metadata/D2TV" value="ISPBound"/>\n</widget>'
            )
            make_wgt(override_ok, {**runtime, 'config.xml': cfg_override_d2tv})
            builder_ok = Builder(trust, {'artifacts': {'hub': str(override_ok)}}, base / 'build-ok')
            with patch('tvsetup.artifacts.verify_package', side_effect=fake_verify):
                out_path, _ = builder_ok.package(action)
                self.assertTrue(out_path.exists())

if __name__=='__main__':unittest.main()
