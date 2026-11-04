import asyncio, functools, hashlib, json, os, pathlib, sys, threading, time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote
from playwright.async_api import async_playwright

ROOT = pathlib.Path(os.environ["GAME_JUDGE_WORK"]).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
SOURCE = pathlib.Path(os.environ["GAME_JUDGE_SOURCE"]).resolve()
ENTRY = os.environ.get("GAME_JUDGE_ENTRY", "index.html")
REPOSITORY = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPOSITORY))
sys.path.insert(0, str(REPOSITORY / "runtime_module"))
from app.config import browser_launch_args

class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

OBSERVE = """() => {
 const d=window.__efs_debug,E=d.europe,c=d.company,t=d.truck,b=E.board;
 const root=d.scene.getObjectByName('player-tractor');
 const text=s=>document.querySelector(s)?.textContent??null;
 const ground=E.active?E.sampleGround(t.centerX,t.centerZ,t.yaw):null;
 const cities=E.W?[...E.W.cities.values()].map(ch=>({name:ch.mc.city.name,size:ch.mc.cls.id,radius:ch.mc.R,counts:ch.counts,landmark:ch.landmark?{name:ch.landmark.name,key:ch.landmark.key,height:ch.landmark.h}:null})): [];
 const actor=root?{uuid:root.uuid,position:root.position.toArray(),rotation:[root.rotation.x,root.rotation.y,root.rotation.z],matrix_world:root.matrixWorld.elements.slice(),running_gear:root.getObjectByName('running-gear')?.children.map(o=>({name:o.name,uuid:o.uuid,matrix_world:o.matrixWorld.elements.slice()}))}:null;
 const geometry=[];
 if(E.active&&E.net.byName('Monaco')&&E.info(t.centerX,t.centerZ,ground.y).nearest_city==='Monaco'){
  const city=E.M.cities[E.net.byName('Monaco').id],x=city.x-E.W.origin.x,z=city.z-E.W.origin.z;
  E.W.layers.roads?.traverse(o=>{if(!o.name.startsWith('roads-')||!o.geometry)return;const p=o.geometry.getAttribute('position'),ys=[];
   for(let i=0;i+1<p.count;i+=2){if(Math.hypot((p.getX(i)+p.getX(i+1))/2-x,(p.getZ(i)+p.getZ(i+1))/2-z)<1)ys.push(p.getY(i));}
   if(ys.length)geometry.push({mesh:o.name,uuid:o.uuid,endpoint_heights:ys});
  });
 }
 const job=j=>({id:j.id,status:j.status,volume:j.volume,origin:j.originName,destination:j.destName});
 const action=document.querySelector('#ck-action'),rect=action?.getBoundingClientRect();
 return {frame:d.G.frame,sim_time:d.G.simTime,phase:d.G.phase,mode:d.G.mode,camera:d.G.camera,
  vehicle:c.vehicle,vehicle_spec:c.vehicleSpec(),components:[...c.parts],garage:c.garage,
  actor,physical:{x:t.centerX,z:t.centerZ,yaw:t.yaw,speed:t.v,steer:t.steer,power:t.power},
  road:E.active?E.info(t.centerX,t.centerZ,ground.y).road:null,
  ground:ground?{y:ground.y,grade:ground.grade,cross:ground.cross}:null,cities,road_geometry:geometry,
  freight:b?{accepted:b.accepted.map(job),delivered:b.delivered.map(job),used:b.used(),capacity:c.vehicleSpec().capacity,last_T:d.G.eu.lastT,animation:d.G.eu.anim}:null,
  hud:{whole:text('#hud'),topright:text('#topright'),cargo:text('#hud-cargo'),job:text('#hud-job'),cockpit_action:text('#ck-action'),cockpit_action_visible:!!rect&&rect.width>0&&rect.height>0&&getComputedStyle(action).visibility!=='hidden'}
 };
}"""

async def main():
    hashes = {str(p.relative_to(SOURCE)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in SOURCE.rglob("*") if p.is_file() and p.suffix in {".js", ".html"}}
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(SOURCE)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    records, errors = [], []
    start = time.monotonic()
    def save(status, failure=None):
        value = {"schema":"u008-source-state-native-capture/v1","status":status,
                 "source":str(SOURCE),"source_sha256":hashes,
                 "scope":"read-only original Source; original zero-speed position APIs prepare destinations/geometry, never prove route traversal",
                 "events":records,"page_errors":errors,"failure":failure,
                 "purpose":"Acquire original native observations, not automatically award parent PASS",
                 "model_calls":0,"model_tokens":0,"browser_calls":1}
        (ROOT / "native-state.json").write_text(json.dumps(value, ensure_ascii=False, indent=2))
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            try:
                page = await browser.new_page(viewport={"width":1280,"height":720})
                page.on("pageerror", lambda e: errors.append(str(e)))
                await page.goto("http://127.0.0.1:"+str(server.server_port)+"/"+quote(ENTRY,safe="/")+"?debug=1")
                await page.wait_for_function("!!window.__arena_state?.ready")
                async def action(label, method, preparation=False):
                    before=(time.monotonic()-start)*1000
                    await method()
                    frame=await page.evaluate("window.__efs_debug.G.frame")
                    await page.wait_for_function("window.__efs_debug.G.frame > "+str(frame+1))
                    state=await page.evaluate(OBSERVE)
                    records.append({"label":label,"source_preparation":preparation,
                                    "native_input":not preparation,
                                    "host_start_ms":before,"host_end_ms":(time.monotonic()-start)*1000,"state":state})
                    save("running")
                async def key(k):
                    await page.keyboard.press(k)
                async def loc(s):
                    await page.locator(s).click()
                async def city(name):
                    await page.evaluate("(name)=>window.__efs_debug.gotoCity(name)", name)
                async def edge(direction):
                    await page.evaluate("(dir)=>window.__efs_debug.gotoEdge(193,47524,dir)", direction)
                async def hold(k, ms):
                    await page.keyboard.down(k)
                    await page.wait_for_timeout(ms)
                    await page.keyboard.up(k)
                async def animation_end():
                    await page.wait_for_function("!window.__efs_debug.G.eu.anim",timeout=30000)
                await action("Europe1:100",lambda:loc("#mode-eu100"))
                await action("job_board",lambda:key("j"))
                for jid in ["J101","J102","J103"]:
                    await action("accept_"+jid,lambda jid=jid:loc('#jb-market .job:has-text("'+jid+' ·") button.buy'))
                await action("job_board_close",lambda:key("j"))
                await action("start",lambda:key("Enter"))
                await action("cockpit",lambda:key("c"))
                await action("native_T_load_all_fit",lambda:key("t"))
                await action("load_animation_complete",animation_end,True)
                await action("destination_prepare_Odense",lambda:city("Odense"),True)
                await action("native_T_unload_Odense",lambda:key("t"))
                await action("unload_animation_complete",animation_end,True)
                await action("settings",lambda:key("o"))
                await action("original_funding_checkbox",lambda:loc("#st-debug"))
                await action("buy_Urban_while_driving",lambda:loc('#st-list .item:has(.nm > b:text-is("Urban Cargo 4x2")) button.buy'))
                await action("settings_close",lambda:loc("#st-close"))
                await action("buy_garage_G",lambda:key("g"))
                await action("owned_garage_settings",lambda:key("o"))
                await action("components_tab",lambda:loc('#st-tabs button:text-is("Components")'))
                await action("equip_engine_component",lambda:loc('#st-list .item:has(.nm > b:text-is("Engine tune — Stage 1")) button.buy'))
                await action("leave_garage",lambda:loc("#st-close"))
                await action("Monaco_geometry_prepare",lambda:city("Monaco"),True)
                for name in ["Paris","Geneva"]:
                    await action("city_geometry_"+name,lambda name=name:city(name),True)
                await action("uphill_prepare",lambda:edge(1),True)
                await action("native_uphill_drive",lambda:hold("ArrowUp",1800))
                await action("downhill_prepare",lambda:edge(-1),True)
                await action("native_downhill_drive",lambda:hold("ArrowUp",1800))
            finally:
                await browser.close()
        now={name:hashlib.sha256((SOURCE/name).read_bytes()).hexdigest() for name in hashes}
        if now!=hashes:
            raise RuntimeError("Original Source changed during capture")
        save("completed")
    except Exception as e:
        save("failed",str(e))
        raise
    finally:
        server.shutdown()
        server.server_close()

if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(),240))
