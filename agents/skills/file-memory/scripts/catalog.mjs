#!/usr/bin/env node
// Known-project pointers only. No discovery, knowledge import, or access grants.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {actor,Blocked,publishBytes} from './memory.mjs';

const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const LIMIT=16000, COUNT=500, TOTAL=2_000_000;
const bad=()=> {throw new Blocked('Catalog unavailable, unsafe or inconsistent');};
const digest=b=>crypto.createHash('sha256').update(b).digest('hex');
const equal=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const environment=()=>actor().execution_environment;
function clean(v,max=1024){if(typeof v!=='string'||!v.trim()||v.length>max||/[\x00-\x1f\x7f]/.test(v)||/-----BEGIN .*PRIVATE KEY|(?:api[_ -]?key|password|access[_ -]?token)\s*[:=]/i.test(v))bad();return v;}
function safePath(p,dir=false){p=path.resolve(p);for(let c=p;;){const s=fs.lstatSync(c);if(s.isSymbolicLink())bad();const parent=path.dirname(c);if(parent===c)break;c=parent;}if(dir&&!fs.lstatSync(p).isDirectory())bad();return p;}
function file(p){safePath(p);if(!fs.lstatSync(p).isFile())bad();}
function bytes(p){file(p);const fd=fs.openSync(p,'r');try{const b=Buffer.alloc(LIMIT+1);let n=0;while(n<b.length){const got=fs.readSync(fd,b,n,b.length-n,null);if(!got)break;n+=got;}if(n>LIMIT)bad();return b.subarray(0,n);}finally{fs.closeSync(fd);}}
function directory(p){if(!fs.existsSync(p)){safePath(path.dirname(path.resolve(p)),true);try{fs.mkdirSync(p);}catch(e){if(e.code!=='EEXIST')throw e;}}return safePath(p,true);}
function publish(dir,name,b){return publishBytes(dir,name,b);}
function sourcePath(root,env){return (env==='windows'?path.win32:path.posix).join(root,'.agent-memory','PROJECT.txt');}
function identity(root,project){
  safePath(root,true);const marker=sourcePath(root,environment());file(marker);
  const expected=Buffer.from(`Project memory identity (explicitly confirmed root)\n${project}\n`);
  if(!bytes(marker).equals(expected))bad();
}
function validation(r){
  if(!r||!equal(Object.keys(r).sort(),['actor','environment','name','project_id','recorded_at','registration_id','root_path','source_path','version']))bad();
  if(r.version!==1||!UUID.test(r.registration_id)||!UUID.test(r.project_id))bad();clean(r.name,96);clean(r.root_path);clean(r.source_path);
  if(!['windows','wsl','linux','container','darwin','freebsd'].includes(r.environment))bad();
  const p=r.environment==='windows'?path.win32:path.posix;if(!p.isAbsolute(r.root_path)||r.source_path!==sourcePath(r.root_path,r.environment))bad();
  if(typeof r.recorded_at!=='string'||!/^\d{4}-\d{2}-\d{2}T.*Z$/.test(r.recorded_at)||!Number.isFinite(Date.parse(r.recorded_at)))bad();
  const a=r.actor;if(!a||!equal(Object.keys(a).sort(),['agent_id','attribution','client_environment','execution_environment','session_id'])||a.execution_environment!==r.environment)bad();
  for(const v of [a.agent_id,a.client_environment])if(!/^[a-z0-9][a-z0-9._-]{0,95}$/.test(v))bad();
  if(a.session_id!=='unknown'&&!UUID.test(a.session_id))bad();
  if(!a.attribution||!equal(Object.keys(a.attribution).sort(),['agent_id','client_environment','execution_environment','session_id'])||a.attribution.execution_environment!=='automatic'||!['claimed','unknown'].includes(a.attribution.agent_id)||!['claimed','unknown'].includes(a.attribution.client_environment)||!['inherited','unknown'].includes(a.attribution.session_id))bad();
  return r;
}
export function encodeRegistration(r){validation(r);const b=Buffer.from('# Known project — pointer metadata only\n\n```json\n'+JSON.stringify(r,null,2)+'\n```\n\nKnowledge stays in the explicitly registered project root. This pointer grants no access or authority.\n');if(b.length>LIMIT)bad();return b;}
function decode(b){const raw=b.toString('utf8');if(!Buffer.from(raw).equals(b)||raw.includes('\r'))bad();const match=raw.match(/^# Known project — pointer metadata only\n\n```json\n([\s\S]*?)\n```/);if(!match)bad();const r=validation(JSON.parse(match[1]));if(!encodeRegistration(r).equals(b))bad();return r;}
function snapshot(catalog){
  catalog=safePath(catalog,true);const dir=path.join(catalog,'registrations');safePath(dir,true);
  const names=()=>{const all=fs.readdirSync(dir).filter(n=>!n.startsWith('.tmp-')).sort();if(all.length>COUNT)bad();return all;};
  for(let attempt=0;attempt<3;attempt++){
    const first=names();let total=0;const raw=first.map(name=>{const p=path.join(dir,name),b=bytes(p);total+=b.length;if(total>TOTAL)bad();return {name,p,b};});
    if(!equal(first,names())||raw.some(x=>!bytes(x.p).equals(x.b)))continue;
    const entries=raw.map(({name,b})=>{try{const m=name.match(/^([0-9a-f-]{36})--([0-9a-f]{64})\.md$/);if(!m||!UUID.test(m[1])||digest(b)!==m[2])bad();const r=decode(b);if(r.registration_id!==m[1])bad();return {status:'REGISTERED',file:name,hash:m[2],record:r};}catch{return {status:'INVALID',file:name};}});
    const ids=new Map();for(const e of entries)if(e.record){if(!ids.has(e.record.registration_id))ids.set(e.record.registration_id,[]);ids.get(e.record.registration_id).push(e);}
    for(const group of ids.values())if(group.length>1)for(const e of group){e.status='INVALID';delete e.record;delete e.hash;}
    return entries;
  }bad();
}
function check(r){
  if(r.environment!==environment())return 'OTHER_ENVIRONMENT';
  try{safePath(r.root_path,true);file(r.source_path);return bytes(r.source_path).equals(Buffer.from(`Project memory identity (explicitly confirmed root)\n${r.project_id}\n`))?'AVAILABLE':'IDENTITY_MISMATCH';}
  catch(e){return e.code==='ENOENT'?'MISSING':'UNAVAILABLE';}
}
export function list(catalogDir,{check:verify=false}={}){
  if(!fs.existsSync(catalogDir)){safePath(path.dirname(path.resolve(catalogDir)),true);return {status:'EMPTY',entries:[]};}
  safePath(catalogDir,true);if(!fs.existsSync(path.join(catalogDir,'registrations')))return {status:'EMPTY',entries:[]};
  const entries=snapshot(catalogDir);if(verify)for(const e of entries)if(e.record)e.status=check(e.record);
  return {status:'CATALOG',entries};
}
function canonicalRoot(root,env){const p=env==='windows'?path.win32:path.posix;let normalized=p.normalize(root);if(normalized.length>p.parse(normalized).root.length)normalized=normalized.replace(/[\\/]+$/,'');return env==='windows'?normalized.toLowerCase():normalized;}
export function register(catalogDir,root,project,name,{agent,client}={}){
  clean(root);clean(name,96);if(!UUID.test(project)||!path.isAbsolute(root))bad();identity(root,project);
  catalogDir=directory(catalogDir);const registrations=directory(path.join(catalogDir,'registrations'));
  const index=path.join(catalogDir,'PROJECTS.md');
  if(fs.existsSync(index))file(index);else try{publish(catalogDir,'PROJECTS.md',Buffer.from('# Known projects\n\nHuman-maintained notes. Pointer records are in [registrations](registrations/).\n'));}catch(e){if(e.code!=='EEXIST')throw e;file(index);}
  const env=environment(),entries=snapshot(catalogDir);
  if(entries.some(e=>e.status==='INVALID'))bad();
  for(const e of entries){const r=e.record;if(r.project_id===project&&r.environment===env&&canonicalRoot(r.root_path,env)===canonicalRoot(root,env)&&r.name===name)return {status:'NO_CHANGE',registration_id:r.registration_id,hash:e.hash};}
  const r=validation({version:1,registration_id:crypto.randomUUID(),project_id:project,name,root_path:root,environment:env,source_path:sourcePath(root,env),recorded_at:new Date().toISOString(),actor:actor(agent,client)});
  const b=encodeRegistration(r),h=digest(b),d=publish(registrations,r.registration_id+'--'+h+'.md',b);
  if(snapshot(catalogDir).some(e=>e.status==='INVALID'))bad();return {status:'REGISTERED',registration_id:r.registration_id,hash:h,durability:d};
}
function main(){const args=process.argv.slice(2),command=args.shift(),o={};while(args.length){const k=args.shift();if(!/^--[a-z-]+$/.test(k)||!args.length||o[k]!==undefined)bad();o[k]=args.shift();}
  const allowed=['--catalog-dir','--root','--project-id','--name','--screened','--agent-id','--client-environment','--check'];if(Object.keys(o).some(k=>!allowed.includes(k))||!o['--catalog-dir'])bad();let result;
  if(command==='list'){if(o['--check']!==undefined&&!['true','false'].includes(o['--check']))bad();result=list(o['--catalog-dir'],{check:o['--check']==='true'});}
  else if(command==='register'){if(o['--screened']!=='true')bad();result=register(o['--catalog-dir'],o['--root'],o['--project-id'],o['--name'],{agent:o['--agent-id'],client:o['--client-environment']});}else bad();
  process.stdout.write(JSON.stringify(result,null,2)+'\n');}
if(process.argv[1]&&fs.existsSync(process.argv[1])&&fs.realpathSync(process.argv[1])===fileURLToPath(import.meta.url)){try{main();}catch{process.stdout.write('{"status":"BLOCKED","reason":"catalog unavailable, unsafe or inconsistent; preserve records, confirm explicit root and identity"}\n');process.exitCode=2;}}
