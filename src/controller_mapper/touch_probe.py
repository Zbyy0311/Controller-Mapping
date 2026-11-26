"""A standalone page to observe fingers without opening the game."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>触摸验证</title><style>
*{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;overflow:hidden;background:#10212b;color:#daefe9;font:18px system-ui;touch-action:none;user-select:none;-webkit-user-select:none}
canvas{position:fixed;inset:0;width:100%;height:100%;touch-action:none}header{position:fixed;top:20px;left:24px;pointer-events:none}h1{margin:0 0 8px;font-size:28px}p{margin:6px 0;color:#acc9c1}#stats{font-variant-numeric:tabular-nums;color:#73e4ba;font-size:24px}footer{position:fixed;bottom:16px;left:24px;right:16px;pointer-events:none;font-size:14px;color:#acc9c1}
</style><canvas></canvas><header><h1>iPad 触摸验证</h1><p>先用自己的手指试，再检查映射的触点和释放。</p><div id="stats">当前 0 指 · 最多 0 指 · 抬起 0 次</div></header><footer>将 iPad 横屏，收起 Safari 地址栏，或将此页加入主屏幕后打开。此页不读取账号、不上传信息。浏览器可视区与全屏游戏不同，游戏坐标仍须单独校准。</footer><script>
'use strict';
const canvas=document.querySelector('canvas'),ctx=canvas.getContext('2d'),fingers=new Map();
let peak=0,releases=0;
function draw(){
 const ratio=window.devicePixelRatio||1,w=window.innerWidth,h=window.innerHeight;
 if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio)}
 ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);ctx.strokeStyle='#254653';ctx.lineWidth=1;
 for(let i=1;i<4;i++){ctx.beginPath();ctx.moveTo(i*w/4,0);ctx.lineTo(i*w/4,h);ctx.stroke();ctx.beginPath();ctx.moveTo(0,i*h/4);ctx.lineTo(w,i*h/4);ctx.stroke()}
 for(const [id,p] of fingers){ctx.beginPath();ctx.arc(p.x,p.y,26,0,Math.PI*2);ctx.fillStyle='#73e4ba66';ctx.fill();ctx.strokeStyle='#73e4ba';ctx.stroke();ctx.fillStyle='#fff';ctx.font='16px system-ui';ctx.fillText(`${id}  (${Math.round(p.x)},${Math.round(p.y)})`,p.x+32,p.y)}
 document.querySelector('#stats').textContent=`当前 ${fingers.size} 指 · 最多 ${peak} 指 · 抬起 ${releases} 次`;
}
canvas.addEventListener('pointerdown',e=>{if(e.pointerType!=='touch'&&e.pointerType!=='mouse')return;canvas.setPointerCapture(e.pointerId);fingers.set(e.pointerId,{x:e.clientX,y:e.clientY});peak=Math.max(peak,fingers.size);draw();e.preventDefault()});
canvas.addEventListener('pointermove',e=>{if(fingers.has(e.pointerId)){fingers.set(e.pointerId,{x:e.clientX,y:e.clientY});draw()}e.preventDefault()});
for(const type of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(type,e=>{if(fingers.delete(e.pointerId)){releases++;draw()}e.preventDefault()});
window.addEventListener('resize',draw);window.addEventListener('pagehide',()=>{fingers.clear();draw()});draw();
</script></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def serve(host: str, port: int):
    with ThreadingHTTPServer((host, port), Handler) as server:
        print(f"触摸测试页：http://{host}:{server.server_port}/，Ctrl+C 停止。", flush=True)
        server.serve_forever()
