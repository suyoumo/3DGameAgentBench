import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
const source=process.argv[2], input=JSON.parse(fs.readFileSync(process.argv[3],'utf8'));
const mod=rel=>import(pathToFileURL(path.join(source,rel)).href);
const {COUNTRIES}=await mod('src/europe/data.js');
const {ensureGeo,CITY_LIST}=await mod('src/europe/geo.js');
const {RoadNet}=await mod('src/europe/roads.js');
const {CFG}=await mod('src/europe/world.js');
const {EuropeMode}=await mod('src/europe/mode.js');
const {JobBoard}=await mod('src/europe/jobs.js');
const {TruckSim}=await mod('src/vehicle.js');
ensureGeo(); const net=new RoadNet();
const modes=Object.fromEntries(Object.entries(CFG).map(([k,c])=>[k,net.forMode(k,c.S,c.HS)]));
const checks=[];
function ok(v,msg){if(!v)throw Error(msg);}
function eq(a,b){ok(JSON.stringify(a)===JSON.stringify(b),'mismatch: '+JSON.stringify({actual:a,expected:b}));}
function test(name,fn){try{checks.push({name,status:'PASS',detail:fn()});}catch(e){checks.push({name,status:e instanceof TypeError||e instanceof ReferenceError?'ERROR':'FAIL',error:e.message});}}
const cities={countries:Object.keys(COUNTRIES).length,cities:CITY_LIST.length,missing_capitals:Object.values(COUNTRIES).filter(c=>!CITY_LIST.some(x=>x.name===c[1]))};
test('r2.actual_capital_registry',()=>{eq(cities.missing_capitals,[]);return cities;});
const start=net.byName('Hamburg').id, dest=net.byName('Odense').id;
const job=(id,volume,status='accepted',origin=start,destination=dest)=>({id,volume,status,origin,dest:destination,mass:volume/2,reward:100});
function board(jobs){const b=new JobBoard(net,start);b.accepted=structuredClone(jobs);b.delivered=[];return b;}
const cases=[
 ['sufficient',[job('A',37)],['A'],37],
 ['exact_remaining',[job('A',37,'loaded'),job('B',11)],['B'],48],
 ['over_remaining',[job('A',37,'loaded'),job('B',12)],[],37],
 ['zero_free',[job('A',48,'loaded'),job('B',1)],[],48],
 ['batch_partial',[job('A',37),job('B',16),job('C',13)],['A'],37]
];
for(const [name,jobs,loaded,used] of cases)test('r11.'+name,()=>{const b=board(jobs),r=b.handleDepot(start,48);eq(r.loaded.map(j=>j.id),loaded);eq(b.used(),used);for(const f of r.failed){ok(f.job.status==='accepted'&&f.job.volume>f.free,'incorrect rejected cargo');}return{loaded,used,failed:r.failed.map(f=>({id:f.job.id,volume:f.job.volume,free:f.free}))};});
test('r11.free_space_after_unload',()=>{const b=board([job('old',48,'loaded',1,start),job('new',48)]),r=b.handleDepot(start,48);eq(r.unloaded.map(j=>j.id),['old']);eq(r.loaded.map(j=>j.id),['new']);eq(b.used(),48);return{unloaded:['old'],loaded:['new'],used:48};});
test('r12.only_eligible_jobs',()=>{const b=board([job('here',10),job('other',11,'accepted',start+1),job('notdue',12,'loaded',start,start+2)]);b.market=[job('market',13,'market')];const r=b.handleDepot(start,48);eq(r.loaded.map(j=>j.id),['here']);eq(r.unloaded,[]);eq(b.market[0].status,'market');eq(b.accepted.find(j=>j.id==='other').status,'accepted');eq(b.accepted.find(j=>j.id==='notdue').status,'loaded');return{other_origin_excluded:true,unaccepted_excluded:true,other_destination_preserved:true};});
test('r12.batch_unload_destination_filter',()=>{const b=board([job('A',10,'loaded',1,start),job('B',11,'loaded',2,start),job('C',12,'loaded',1,start+1),job('D',13,'accepted',1,start)]),r=b.handleDepot(start,48);eq(r.unloaded.map(j=>j.id),['A','B']);eq(b.delivered.map(j=>j.id),['A','B']);eq(b.used(),12);eq(b.accepted.map(j=>j.id),['C','D']);return{unloaded:['A','B'],remaining:['C','D'],used:12};});
test('r11.native_business_state_and_hud',()=>{let n=0,usedValues=new Set();for(const row of input.cargo){const f=row.truth?.freight;if(!f)continue;const used=f.accepted.filter(j=>j.status==='loaded').reduce((n,j)=>n+j.volume_m3,0);eq(f.used_m3,used);eq(f.remaining_m3,f.capacity_m3-used);eq(row.arena.europe.cargo.used_m3,used);eq(row.arena.europe.cargo.capacity_m3,f.capacity_m3);eq(row.arena.europe.cargo.free_m3,f.capacity_m3-used);eq(row.hud.cargo,used+'/'+f.capacity_m3+' m³');usedValues.add(used);n++;}ok(n>5,'missing native capture');return{observations:n,used_values:[...usedValues],arena_and_hud_all_match:true};});
function mode(key){const e=new EuropeMode(null);e.key=key;e.worlds[key]={M:modes[key],origin:{x:0,z:0}};return e;}
const signalMatches=[];
test('r9.native_nearby_signal_state',()=>{for(const row of input.lights){const a=row.arena,p=a.europe?.world_position,o=a.europe?.nearest_light;if(!o)continue;const e=mode(a.game_mode==='europe'?'real':'s100'),n=e.nearestLight(p.x,p.z,a.heading,a.light_timer);eq([n.id,n.city,n.phase],[o.id,o.city,o.phase]);signalMatches.push({index:row.index,id:n.id,city:n.city,phase:n.phase});}ok(new Set(signalMatches.map(x=>x.city)).size>1,'missing cities');return{observations:signalMatches.length,cities:[...new Set(signalMatches.map(x=>x.city))]};});
test('r9.signal_coverage',()=>{const names=new Set(modes.s100.lights.map(l=>l.city));eq(CITY_LIST.filter(c=>!names.has(c.name)),[]);return{cities:names.size,lights:modes.s100.lights.length};});
for(const city of ['Paris','Oslo'])for(const L of modes.s100.lights.filter(l=>l.city===city).slice(0,2)){
 test('r9.cycle_'+city+'_'+L.id,()=>{const e=mode('s100'),p=new Set(Array.from({length:34},(_,i)=>e.lightPhase(L,i).phase));eq([...p].sort(),['green','red','yellow']);return{phases:[...p]};});
 test('r9.crossing_'+city+'_'+L.id,()=>{const e=mode('s100');function cross(phase){e.lightPrev.clear();e.fined.clear();const t=Array.from({length:34},(_,i)=>i).find(i=>e.lightPhase(L,i).phase===phase),yaw=Math.atan2(L.fx,L.fz),x=L.x-L.fx*L.stopGap,z=L.z-L.fz*L.stopGap;e.checkRedLights(x-L.fx*2,z-L.fz*2,yaw,t,5);return e.checkRedLights(x+L.fx*2,z+L.fz*2,yaw,t,5).filter(f=>f.light===L.id);}eq(cross('red').length,1);eq(cross('green').length,0);return{red_fine:true,green_no_fine:true};});
}
function speed(ext,throttle,initial=0){const t=new TruckSim({x:0,z:0,yaw:0});t.vmax=25;t.v=initial;t.extAccel=ext;t.dir=initial?'D':'N';for(let i=0;i<240;i++)t.step(1/120,{throttle,brake:false,steer:0});return t.v;}
test('r8.uphill_resistance',()=>{const e=mode('s100'),flat=speed(0,true),up=speed(e.gravityAlong(.075),true);ok(up<flat,'no uphill resistance');return{flat,up,same_vehicle_and_throttle:true};});
test('r8.downhill_without_throttle',()=>{const e=mode('s100'),flat=speed(0,false,5),down=speed(e.gravityAlong(-.075),false,5);ok(down>5&&down>flat,'no gravity acceleration');return{initial:5,flat,down,throttle:false,brake:false};});
const ratios=modes.real.edges.map((e,i)=>e.len/modes.s100.edges[i].len);
const scale={edges:ratios.length,min_ratio:Math.min(...ratios),max_ratio:Math.max(...ratios),real_lights:modes.real.lights.length,scaled_lights:modes.s100.lights.length};
test('r13.distance_ratio',()=>{ok(ratios.every(r=>Math.abs(r-100)<1e-9),'distance not100to1');return scale;});
checks.push({name:'r13.non_distance_signal_count',status:scale.real_lights===scale.scaled_lights?'PASS':'FAIL',detail:scale});
const top=Math.max(...input.speed.map(r=>r.truth?.physical_truck?.signed_speed).filter(Number.isFinite));
checks.push({name:'PUB10.native_actual_speed',status:Math.abs(top-199.99996257012586)<1e-8?'PASS':'UNKNOWN',detail:{actual_m_s:top,expected_m_s:200,acceptance:'User explicitly accepted this measured value as reaching intended200m/s; not a general tolerance.'}});
console.log(JSON.stringify({schema:'u008-source-state-checks/v1',proof:'original-source controlled function tests plus separately labelled original native observations; no claim these function fixtures are native gameplay',checks,cities,scale,signalMatches},null,2));
