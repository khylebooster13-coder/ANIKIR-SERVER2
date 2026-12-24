import argparse
import email.utils
import gzip
import json
import re
import mimetypes
import socket
import sys
import threading
import time
import traceback
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anilist
import config
import db
import dbsync
import kir_opencode as kir
import mailer
import news
import onair
import stream

news.init(db.DATA_DIR)
anilist.init(db.DATA_DIR)
stream.init(db.DATA_DIR)

SITE_DIR = config.WEB_DIR
COOKIE = "anikir_session"
COOKIE_FLAGS = "HttpOnly; SameSite=Lax; Path=/" + ("; Secure" if config.SECURE_COOKIE else "")
MAX_BODY = 6_000_000
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/vnd.android.package-archive", ".apk")

HASHED = re.compile(r"^assets/.+-[\w-]{8}\.(js|css)$")
ZIPPABLE = ("text/", "application/json", "image/svg+xml")
_gz_cache = {}
_gz_lock = threading.Lock()
WELCOME = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ANIKIR · ON AIR</title>
<meta name="robots" content="noindex,nofollow">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='15' fill='%23FF5A3C'/%3E%3Cpath d='M17 49 L32 15 L47 49' fill='none' stroke='%23fff' stroke-width='7.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Geist:ital,wght@0,500;0,700;0,900;1,900&family=Geist+Mono:wght@500&display=swap" rel="stylesheet">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@900&text=%E6%94%BE%E9%80%81%E4%B8%AD%E6%AC%A1%E5%9B%9E%E3%83%89%E3%83%B3%EF%BC%81%E4%BB%8A%E5%A4%9C&display=swap" rel="stylesheet">
<link rel="preload" as="image" href="/kir.webp">
<style>
:root{color-scheme:dark;--a:#FF5A3C;--red:#e8202c;--ink:#0b0b0c}
*{box-sizing:border-box}html,body{height:100%}
body{margin:0;overflow:hidden;background:#000;color:#fff;font:15px/1.35 Geist,"Segoe UI",system-ui,sans-serif}
.tv{position:fixed;inset:0;overflow:hidden;background:#0c0c0e}
.static{position:absolute;inset:-12%;will-change:transform;opacity:.16;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='220' height='220'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='2' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 1 0 0 0 0 1 0 0 0 0 1 0 0 0 1.4 -.2'/%3E%3C/filter%3E%3Crect width='220' height='220' filter='url(%23n)'/%3E%3C/svg%3E");animation:jit .5s steps(4) infinite}
.grain{opacity:.07}
@keyframes jit{25%{transform:translate(-6%,4%)}50%{transform:translate(5%,-7%)}75%{transform:translate(-3%,-4%)}}
.still{position:absolute;inset:-1.5%;background:center/cover no-repeat;opacity:0;transition:opacity 2s cubic-bezier(.4,0,.2,1);filter:saturate(.8) contrast(1.06);animation:pan 40s ease-in-out infinite alternate}
.still.on{opacity:1}@keyframes pan{to{transform:scale(1.03) translate(-1%,-.6%)}}
.shade{position:absolute;inset:0;background:linear-gradient(90deg,rgba(0,0,0,.82),rgba(0,0,0,.45) 45%,rgba(0,0,0,.25) 70%,rgba(0,0,0,.5)),linear-gradient(180deg,rgba(0,0,0,.5),transparent 20%,transparent 70%,rgba(0,0,0,.75)),radial-gradient(ellipse at center,transparent 55%,rgba(0,0,0,.5))}
.scan{position:absolute;inset:0;pointer-events:none;background:repeating-linear-gradient(0deg,rgba(0,0,0,.22) 0 1px,transparent 1px 3px)}
.bug{position:absolute;left:28px;top:24px;z-index:3;display:flex;align-items:center;gap:10px;opacity:.85;filter:drop-shadow(0 2px 6px rgba(0,0,0,.6))}
.bug svg{width:34px;height:34px}.bug b{font-weight:900;font-size:19px;letter-spacing:.04em}.bug b i{font-style:normal;color:var(--a)}
.right{position:absolute;right:28px;top:22px;z-index:3;display:flex;align-items:center;gap:14px}
.onair{font-weight:900;font-size:15px;letter-spacing:.14em;padding:6px 12px 6px 30px;border-radius:4px;background:var(--red);position:relative;
box-shadow:0 0 0 2px rgba(255,255,255,.85),0 0 22px 4px rgba(232,32,44,.75)}
.onair::after{content:"";position:absolute;inset:0;border-radius:inherit;box-shadow:0 0 34px 10px rgba(232,32,44,.6);opacity:0;will-change:opacity;pointer-events:none;animation:halo 2.4s ease-in-out infinite}
@keyframes halo{50%{opacity:1}}
.onair::before{content:"";position:absolute;left:11px;top:50%;width:9px;height:9px;margin-top:-4.5px;border-radius:50%;background:#fff;animation:blink 1.2s steps(1) infinite}
@keyframes blink{50%{opacity:.15}}
.clock{font:500 22px/1 "Geist Mono",Consolas,monospace;letter-spacing:.04em;text-shadow:0 2px 8px rgba(0,0,0,.8)}
.card{position:absolute;left:clamp(24px,5vw,72px);top:50%;transform:translateY(-52%);max-width:min(54vw,720px);z-index:2}
.ep{display:inline-flex;align-items:center;gap:10px;background:#fff;color:var(--ink);font-weight:900;font-size:14px;letter-spacing:.22em;padding:6px 14px;transform:skewX(-10deg);box-shadow:5px 5px 0 var(--a);opacity:0;animation:cut .01s .5s forwards}
.ep b{font-size:20px;letter-spacing:0;color:var(--red)}
.card h1{margin:18px 0 0;font:italic 900 clamp(48px,7.4vw,112px)/.86 Geist,"Segoe UI",sans-serif;letter-spacing:-.045em;text-transform:uppercase}
.card h1 span{display:block;-webkit-text-stroke:2px #000;paint-order:stroke fill;text-shadow:6px 6px 0 var(--a);opacity:0;animation:slam .45s cubic-bezier(.2,1.4,.4,1) forwards}
.card h1 span:nth-child(1){animation-delay:.75s}.card h1 span:nth-child(2){animation-delay:1s;color:#fff}
.card h1 span:nth-child(2) i{font-style:inherit;color:var(--a);text-shadow:6px 6px 0 #000}
.meta{display:flex;flex-wrap:wrap;gap:8px 18px;margin-top:18px;font-weight:700;font-size:14px;letter-spacing:.04em;color:#d8d8dc;text-shadow:0 2px 8px rgba(0,0,0,.9);opacity:0;animation:cut .01s 1.6s forwards}
.meta b{font:500 15px "Geist Mono",Consolas,monospace;color:#fff}
.meta span+span::before{content:"";display:inline-block;width:5px;height:5px;margin:0 18px 3px 0;background:var(--a);transform:rotate(45deg)}
@keyframes cut{to{opacity:1}}
@keyframes slam{0%{opacity:0;transform:translateX(-40px) skewX(12deg)}100%{opacity:1;transform:none}}
.panel{position:absolute;right:clamp(24px,6vw,96px);top:50%;width:clamp(250px,27vw,390px);aspect-ratio:4/5;z-index:2;
transform:translateY(-54%) rotate(3deg);opacity:0;animation:pop .5s 1.9s cubic-bezier(.2,1.5,.4,1) forwards}
.frame{position:absolute;inset:0;border:5px solid var(--ink);box-shadow:0 0 0 3px #fff,14px 14px 0 rgba(0,0,0,.55);overflow:hidden;background:var(--a)}
.frame::before{content:"";position:absolute;inset:-40%;will-change:transform;background:repeating-conic-gradient(from 0deg at 50% 50%,rgba(255,255,255,.26) 0 2deg,transparent 2deg 9deg);animation:spin 60s linear infinite}
.frame::after{content:"";position:absolute;inset:0;background:radial-gradient(rgba(0,0,0,.22) 1.3px,transparent 1.7px) 0 0/8px 8px;-webkit-mask:linear-gradient(0deg,#000,transparent 70%);mask:linear-gradient(0deg,#000,transparent 70%)}
@keyframes spin{to{transform:rotate(360deg)}}
.frame img{position:absolute;left:50%;bottom:-2%;height:96%;transform:translateX(-50%);z-index:1;filter:drop-shadow(0 0 0 #fff) drop-shadow(4px 0 0 var(--ink)) drop-shadow(-4px 0 0 var(--ink))}
.who{position:absolute;left:-5px;bottom:-5px;z-index:2;background:var(--ink);color:#fff;font-weight:900;font-size:13px;letter-spacing:.24em;padding:6px 12px 5px 14px}
.who i{font-style:normal;color:var(--a)}
.bubble{position:absolute;left:-22%;top:-9%;z-index:3;max-width:74%;background:#fff;color:var(--ink);border:3px solid var(--ink);border-radius:50%/46%;padding:18px 24px;text-align:center;
font-weight:900;font-size:clamp(14px,1.25vw,17px);line-height:1.2;transform:rotate(-6deg);box-shadow:5px 5px 0 rgba(0,0,0,.45);opacity:0;animation:pop .35s 2.5s cubic-bezier(.2,1.5,.4,1) forwards}
.bubble::after{content:"";position:absolute;right:20%;bottom:-20px;border:12px solid transparent;border-top:20px solid var(--ink);border-bottom:0;transform:rotate(-18deg)}
.bubble::before{content:"";position:absolute;right:calc(20% + 4px);bottom:-13px;z-index:1;border:8px solid transparent;border-top:15px solid #fff;border-bottom:0;transform:rotate(-18deg)}
.sfx{position:absolute;right:-10%;top:-12%;z-index:3;font:900 clamp(46px,5.6vw,84px)/1 "Noto Sans JP","Yu Gothic","Meiryo",sans-serif;color:#fff;-webkit-text-stroke:3px var(--ink);paint-order:stroke fill;
text-shadow:5px 5px 0 var(--red);transform:rotate(12deg);opacity:0;animation:don .4s 2.15s cubic-bezier(.2,1.8,.4,1) forwards}
@keyframes pop{0%{opacity:0;scale:.7}100%{opacity:1;scale:1}}
@keyframes don{0%{opacity:0;scale:2.2}100%{opacity:1;scale:1}}
.tbc{position:relative;display:inline-block;margin-top:30px;z-index:3;text-decoration:none;color:#fff;opacity:0;animation:cut .01s 2.9s forwards}
.tbc .tc{display:block;margin:0 0 8px 2px;font:italic 900 13px/1 Geist,"Segoe UI",sans-serif;letter-spacing:.18em;text-transform:uppercase;color:#fff;text-shadow:0 2px 8px rgba(0,0,0,.9)}
.tbc .tc::after{content:" →";color:var(--a)}
.tbc .ar{position:relative;display:flex;align-items:center;gap:14px;padding:14px 64px 14px 16px;background:var(--a);
clip-path:polygon(0 0,calc(100% - 38px) 0,100% 50%,calc(100% - 38px) 100%,0 100%);transition:transform .18s,background .18s}
.tbc .ar::after{content:"";position:absolute;top:0;bottom:0;left:0;width:30%;background:linear-gradient(100deg,transparent,rgba(255,255,255,.45),transparent);transform:translateX(-140%) skewX(-20deg);will-change:transform;animation:shine 3.4s 3.4s ease-in-out infinite;pointer-events:none}
@keyframes shine{0%{transform:translateX(-140%) skewX(-20deg)}45%,100%{transform:translateX(420%) skewX(-20deg)}}
.tbc:hover .ar,.tbc:focus-visible .ar{transform:translateX(6px);background:#ff7458}
.tbc:focus-visible{outline:none}.tbc:focus-visible .ar{box-shadow:inset 0 0 0 3px #fff}
.tbc .pl{flex:none;display:grid;place-items:center;width:38px;height:38px;border-radius:50%;background:#fff}
.tbc .pl svg{width:16px;height:16px;margin-left:3px;fill:var(--a)}
.tbc .ar span{display:block;font:900 24px/1 Geist,"Segoe UI",sans-serif;letter-spacing:-.01em}
.tbc .ar small{display:block;margin-top:4px;font-weight:700;font-size:12px;letter-spacing:.06em;color:rgba(255,255,255,.88)}
.lineup{margin-top:24px;min-height:142px}
.lu-h{display:flex;align-items:center;gap:10px;margin-bottom:12px;font-weight:900;font-size:12px;letter-spacing:.2em;text-transform:uppercase;text-shadow:0 2px 8px rgba(0,0,0,.9);opacity:0;animation:cut .01s 3s forwards}
.lu-h b{font:900 14px/1 "Noto Sans JP","Yu Gothic","Meiryo",sans-serif;letter-spacing:.04em;background:#fff;color:var(--ink);padding:4px 8px;transform:skewX(-10deg);text-shadow:none}
.lu{display:flex;gap:16px}
.lc{position:relative;display:block;flex:none;width:clamp(150px,13vw,196px);aspect-ratio:16/9;overflow:hidden;color:#fff;text-decoration:none;background:#222 var(--bn) center/cover;
border:3px solid var(--ink);box-shadow:0 0 0 2px #fff,6px 6px 0 rgba(0,0,0,.55);transform:skewX(-6deg) translateY(calc(var(--i) * 10px));
opacity:0;animation:deal .7s var(--d) cubic-bezier(.22,1,.36,1) forwards;transition:transform .18s}
.lc.out{animation:leave .45s var(--o) cubic-bezier(.4,0,.6,1) forwards}
@keyframes leave{0%{opacity:1;translate:0 0}100%{opacity:0;translate:0 -16px}}
a.lc:hover{transform:skewX(-6deg) translateY(calc(var(--i) * 10px - 6px))}
.lc::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,transparent 30%,rgba(0,0,0,.88))}
.lc .t{position:absolute;left:6px;top:6px;z-index:1;background:var(--ink);font:500 11px/1 "Geist Mono",Consolas,monospace;letter-spacing:.04em;padding:4px 6px}
.lc.now .t{background:var(--red);font:900 11px/1 Geist,"Segoe UI",sans-serif;letter-spacing:.16em}
.lc .n{position:absolute;left:9px;right:9px;bottom:7px;z-index:1;font-weight:900;font-size:12.5px;line-height:1.15;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
@keyframes deal{0%{opacity:0;translate:0 22px}100%{opacity:1;translate:0 0}}
@media(max-height:760px) and (min-width:761px){.lineup{display:none}}
.tick{position:absolute;left:0;right:0;bottom:36px;height:44px;z-index:3;display:flex;background:rgba(10,10,12,.92);border-top:2px solid var(--a);overflow:hidden}
.tick .lab{flex:none;position:relative;z-index:2;box-shadow:10px 0 14px rgba(10,10,12,.95);display:flex;align-items:center;gap:8px;padding:0 16px;background:var(--red);font-weight:900;letter-spacing:.12em;font-size:13px}
.tick .lab b{font:900 14px/1 "Noto Sans JP","Yu Gothic",sans-serif;letter-spacing:.04em}
.tick .run{display:flex;align-items:center;white-space:nowrap;font-weight:700;font-size:15px;letter-spacing:.03em;animation:roll 38s linear infinite;padding-left:100%}
.tick .run span{padding:0 22px}.tick .run span::after{content:"";display:inline-block;width:6px;height:6px;margin-left:44px;background:var(--a);transform:rotate(45deg);vertical-align:2px}
@keyframes roll{to{transform:translateX(-100%)}}
@media(max-width:760px){.bug b{display:none}.clock{font-size:16px}.onair{font-size:12px}
.card{top:84px;transform:none;left:20px;right:20px;max-width:none}.card h1{font-size:clamp(40px,12vw,56px);margin-top:14px}.card h1 span{-webkit-text-stroke:1.5px #000;text-shadow:4px 4px 0 var(--a)}
.card h1 span:nth-child(2) i{text-shadow:4px 4px 0 #000}.meta{margin-top:12px;font-size:13px}
.panel{top:auto;bottom:160px;right:22px;width:min(45vw,200px);transform:rotate(3deg)}.bubble{left:-92%;top:-14%;max-width:none;width:86%;font-size:13px;padding:12px 14px}
.sfx{font-size:44px;right:-4%;top:-14%}.tbc{position:fixed;bottom:80px;left:20px;margin:0}.lineup{position:fixed;left:26px;bottom:190px;margin:0;min-height:0}.lu-h{display:none}.lu{gap:0}.lc{width:56px;aspect-ratio:2/3;background-image:var(--cv);margin-right:-10px;transform-origin:50% 100%;transform:rotate(calc(var(--i) * 9deg - 9deg)) translateY(calc(var(--i) * 4px))}a.lc:hover{transform:rotate(calc(var(--i) * 9deg - 9deg)) translateY(-6px)}.lc .n{display:none}.lc .t{font-size:8px;padding:3px 3px;left:2px;top:3px;white-space:nowrap;letter-spacing:0}.lc.now .t{font-size:9px}.tbc .ar span{font-size:20px}.tbc .ar{padding:11px 56px 11px 12px}.tbc .pl{width:34px;height:34px}
.tick{bottom:24px;height:38px}.tick .run{font-size:13px}}
@media(max-height:560px) and (min-width:761px){.panel{width:clamp(200px,22vw,300px)}.card h1{font-size:clamp(40px,6vw,80px)}}
</style></head><body>
<div class="tv">
<div class="static"></div>
<div class="still" id="still"></div><div class="shade"></div><div class="static grain"></div><div class="scan"></div>
<div class="bug"><svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="15" fill="#FF5A3C"/><path d="M17 49 L32 15 L47 49" fill="none" stroke="#fff" stroke-width="7.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M29.5 37.2 L29.5 46.3 L37.4 41.75 Z" fill="#fff" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/></svg><b>ANI<i>KIR</i></b></div>
<div class="right"><div class="clock" id="clock">--:--:--</div><div class="onair">ON AIR</div></div>
<main class="card">
<div class="ep">EPISODE <b>&infin;</b></div>
<h1><span>The server</span><span><i>awakens</i></span></h1>
<div class="meta"><span>Runtime <b id="up">__UP__</b></span><span>Now airing on ANIKIR</span></div>
<div class="lineup" id="lineup"></div>
__LINK__
</main>
<aside class="panel" aria-label="KIR"><div class="frame"><img src="/kir.webp" alt="KIR"><div class="who"><i>&#9632;</i> KIR</div></div>
<div class="sfx">ドン！</div><div class="bubble">Server's awake!<br>Come watch with me.</div></aside>
<div class="tick"><div class="lab"><b>放送中</b>LIVE</div><div class="run"><span>Now airing: ANIKIR, episode &infin;</span><span>On air for <b class="upx">__UP__</b></span><span>KIR is awake and waiting</span><span>Up next: your watch list</span><span id="show">Tonight's still: loading&hellip;</span></div></div>
</div>
<script>
(function(){var up=__UPS__,t0=Date.now(),site="__SITE__",PRE=__PRE__,LIVE=10000,DAY=['SUN','MON','TUE','WED','THU','FRI','SAT'];
function fmt(s){var d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60),x=Math.floor(s%60);return (d?d+'d ':'')+(d||h?h+'h ':'')+m+'m'+(d?'':' '+x+'s')}
function tick(){var s=up+(Date.now()-t0)/1000,n=new Date();document.getElementById('clock').textContent=n.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
document.getElementById('up').textContent=fmt(s);[].forEach.call(document.querySelectorAll('.upx'),function(e){e.textContent=fmt(s)})}
tick();setInterval(tick,1000);
function still(u,title){var old=document.getElementById('still'),e=document.createElement('div');e.className='still';e.style.backgroundImage='url("'+u+'")';
old.parentNode.insertBefore(e,old.nextSibling);old.removeAttribute('id');e.id='still';requestAnimationFrame(function(){requestAnimationFrame(function(){e.className='still on'})});
if(old.classList.contains('on'))setTimeout(function(){old.remove()},1500);else old.remove();document.getElementById('show').textContent="Tonight's still: "+title}
function cards(l){if(l.length<3)return;var box=document.getElementById('lineup'),o=box.querySelector('.lu');if(o){[].forEach.call(o.children,function(c,i){c.style.setProperty('--o',(i*.08)+'s');c.classList.add('out')});setTimeout(function(){o.remove();build(box,l,.05)},650);return}build(box,l,Math.max(0,3.1-(Date.now()-t0)/1000))}
function build(box,l,wait){var row=document.createElement('div'),now=Date.now()/1000;
if(!box.firstChild){var h=document.createElement('div');h.className='lu-h';h.innerHTML='<b>今夜</b>Tonight&#39;s lineup';box.appendChild(h)}
row.className='lu';l.forEach(function(x,i){var c=document.createElement(site?'a':'div'),t=document.createElement('span'),n=document.createElement('span');
if(site)c.href=site;c.className='lc'+(i?'':' now');c.style.setProperty('--i',i);c.style.setProperty('--d',(wait+i*.16)+'s');
c.style.setProperty('--bn','url("'+x.bn+'")');c.style.setProperty('--cv','url("'+x.cv+'")');
t.className='t';if(!i)t.textContent='NOW';else if(x.at&&x.at>now){var d=new Date(x.at*1000);t.textContent=DAY[d.getDay()]+' '+('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2)}else t.textContent='NEXT';
n.className='n';n.textContent=x.title;c.title=x.title+(x.ep&&x.at>now?' \u00b7 episode '+x.ep:'');c.appendChild(t);c.appendChild(n);row.appendChild(c)});
box.appendChild(row)}
function yt(x,s){return x.trailer&&x.trailer.site==='youtube'?'https://i.ytimg.com/vi/'+x.trailer.id+'/'+s+'.jpg':null}
function name(x){return x.title.english||x.title.romaji}
if(PRE&&PRE.still){var im=new Image();im.onload=function(){still(PRE.still.u,PRE.still.title)};im.src=PRE.still.u;cards(PRE.cards||[])}
function at(fn){var w=PRE?t0+LIVE-Date.now():0;w>0?setTimeout(fn,w):fn()}
fetch('https://graphql.anilist.co',{method:'POST',headers:{'Content-Type':'application/json',Accept:'application/json'},
body:JSON.stringify({query:'{Page(perPage:20){media(type:ANIME,sort:TRENDING_DESC,isAdult:false){bannerImage coverImage{medium} title{english romaji} nextAiringEpisode{episode airingAt} trailer{id site}}}}'})})
.then(function(r){return r.json()}).then(function(j){var l=j.data.Page.media.filter(function(m){return m.bannerImage});if(!l.length)return;
var tp=l.slice(0,10),ys=tp.filter(function(x){return yt(x,'x')}),pool=ys.length?ys:tp,m=pool[Math.floor(Math.random()*pool.length)];
var live=l.filter(function(x){return x!==m}).slice(0,3).map(function(x){var a=x.nextAiringEpisode||{};return {title:name(x),bn:yt(x,'mqdefault')||x.bannerImage,cv:(x.coverImage||{}).medium||x.bannerImage,at:a.airingAt,ep:a.episode}});
function go(u){var left=live.length,done=false;function fin(){if(done)return;done=true;at(function(){still(u,name(m));setTimeout(function(){cards(live)},350)})}
live.forEach(function(x){var i=new Image();i.onload=i.onerror=function(){if(--left<=0)fin()};i.src=innerWidth>760?x.bn:x.cv});setTimeout(fin,4000)}
function ban(){var b=new Image();b.onload=function(){go(m.bannerImage)};b.src=m.bannerImage}
var u=yt(m,'maxresdefault');if(u){var y=new Image();y.onload=function(){y.naturalWidth>=1000?go(u):ban()};y.onerror=ban;y.src=u}else ban()})
.catch(function(){if(!PRE)document.getElementById('show').textContent='Technical difficulties: please stand by'})})();
</script></body></html>"""
STARTED = time.time()
KIR_PIC = (config.HERE / "assets" / "kir.webp").read_bytes()


def _uptime():
    s = int(time.time() - STARTED)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m} min"


_fail_lock = threading.Lock()
_share_lock = threading.Lock()
_shares = {}
SHARE_PER_10MIN = 200
REGISTER_PER_HOUR = 5
_login_fails = {}


def lan_addresses():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))


class Handler(BaseHTTPRequestHandler):
    server_version = "ANIKIR/1.0"
    timeout = 60
    log_fn = print

    def log_message(self, fmt, *args):
        Handler.log_fn(f"{self._ip()}  {fmt % args}")

    def log_request(self, code="-", size="-"):
        if str(code) == "200" and (self.path.startswith("/api/anilist") or self.path.startswith("/api/stream/proxy")):
            return
        super().log_request(code, size)

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", headers=None, gz_key=None):
        zipped = False
        if (len(body) > 1024 and ctype.startswith(ZIPPABLE)
                and "gzip" in (self.headers.get("Accept-Encoding") or "")):
            if gz_key:
                with _gz_lock:
                    hit = _gz_cache.get(gz_key)
                if hit is None:
                    hit = gzip.compress(body, 6)
                    with _gz_lock:
                        if len(_gz_cache) > 64:
                            _gz_cache.clear()
                        _gz_cache[gz_key] = hit
                body = hit
            else:
                body = gzip.compress(body, 5)
            zipped = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        if ctype.startswith(ZIPPABLE):
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        if ctype.startswith("text/html"):
            csp = (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' data: https://fonts.gstatic.com; "
                "img-src 'self' data: blob: https:; media-src 'self' blob: https:; "
                "connect-src 'self' https:; frame-src 'self' https:; worker-src 'self' blob:; "
                "object-src 'none'; base-uri 'self'; frame-ancestors 'self'; form-action 'self'"
                + ("; upgrade-insecure-requests" if config.SECURE_COOKIE else "")
            )
            self.send_header("Content-Security-Policy", csp)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj, headers=None):
        self._send(code, json.dumps(obj).encode(), headers=headers)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("Request too large")
        raw = self.rfile.read(n) if n else b"{}"
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError("Bad request")
        return body

    def _token(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie") or "")
        return c[COOKIE].value if COOKIE in c else None

    def _user(self):
        return db.user_for_token(self._token())

    def _ip(self):
        n = config.TRUST_PROXY
        if n:
            hops = [h.strip() for h in (self.headers.get("X-Forwarded-For") or "").split(",") if h.strip()]
            if hops:
                return hops[-n] if len(hops) >= n else hops[0]
        return self.client_address[0]

    def _same_origin_write(self):
        return self.headers.get("X-ANIKIR") == "1"

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            return self._api("GET", path)
        return self._static(path)

    def do_POST(self):
        self._api("POST", urlparse(self.path).path)

    def do_PUT(self):
        self._api("PUT", urlparse(self.path).path)

    def _static(self, path):
        if SITE_DIR is None:
            if path in ("/", "/index.html"):
                link = (f'<a class="tbc" href="{config.SITE_URL}" aria-label="Open ANIKIR"><span class="tc">To be continued</span><div class="ar"><i class="pl"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4l14 8-14 8z"/></svg></i><div><span>Open ANIKIR</span><small>Your watch list</small></div></div></a>' if config.SITE_URL else "")
                pre = json.dumps(onair.load()).replace("</", "<" + chr(92) + "/")
                html = WELCOME.replace("__PRE__", pre).replace("__SITE__", config.SITE_URL.replace(chr(34), "")).replace("__LINK__", link).replace("__UPS__", str(int(time.time() - STARTED))).replace("__UP__", _uptime())
                return self._send(200, html.encode(), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if path.startswith("/onair/"):
                pic = onair.picture(path[7:])
                if pic is None:
                    return self._send(404, b"Not found", "text/plain")
                return self._send(200, pic, "image/jpeg", {"Cache-Control": "public, max-age=86400"})
            if path == "/kir.webp":
                return self._send(200, KIR_PIC, "image/webp", {"Cache-Control": "public, max-age=86400"})
            return self._send(404, b"ANIKIR server: the website is on its own address.", "text/plain; charset=utf-8")
        rel = path.lstrip("/") or "index.html"
        target = (SITE_DIR / rel).resolve()
        if SITE_DIR not in target.parents and target != SITE_DIR:
            return self._send(403, b"Forbidden", "text/plain")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            if "." in Path(rel).name or not (SITE_DIR / "index.html").is_file():
                return self._send(404, b"Not found", "text/plain")
            target = SITE_DIR / "index.html"
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "image/svg+xml", "text/javascript"):
            ctype += "; charset=utf-8"
        code_file = target.suffix in (".html", ".js", ".css")
        mtime = int(target.stat().st_mtime)
        last_mod = email.utils.formatdate(mtime, usegmt=True)
        since = self.headers.get("If-Modified-Since")
        if code_file and since:
            try:
                if int(email.utils.parsedate_to_datetime(since).timestamp()) >= mtime:
                    return self._send(304, b"", ctype, {"Cache-Control": "no-cache", "Last-Modified": last_mod})
            except (TypeError, ValueError):
                pass
        if HASHED.match(target.relative_to(SITE_DIR).as_posix()):
            cache = "public, max-age=31536000, immutable"
        else:
            cache = "no-cache" if code_file else "public, max-age=3600"
        self._send(200, target.read_bytes(), ctype, {"Cache-Control": cache, "Last-Modified": last_mod},
                   gz_key=(str(target), mtime))

    def _api(self, method, path):
        try:
            if path == "/api/health" and method == "GET":
                return self._json(200, {"ok": True, "app": "ANIKIR", "server": True})

            if path == "/api/login" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                ip = self._ip()
                now = time.time()
                b = self._body()
                uname = str(b.get("username", "")).strip().lower()
                ukey = f"user:{uname}" if uname else None
                with _fail_lock:
                    recent = [t for t in _login_fails.get(ip, []) if now - t < 300]
                    _login_fails[ip] = recent
                    urecent = [t for t in _login_fails.get(ukey, []) if now - t < 300] if ukey else []
                    if ukey:
                        _login_fails[ukey] = urecent
                if len(recent) >= 8 or len(urecent) >= 8:
                    return self._json(429, {"error": "Too many attempts. Wait 5 minutes and try again."})
                token, user = db.login(str(b.get("username", "")), str(b.get("password", "")))
                if not token:
                    with _fail_lock:
                        _login_fails.setdefault(ip, []).append(now)
                        if ukey:
                            _login_fails.setdefault(ukey, []).append(now)
                    return self._json(401, {"error": "Wrong username or password."})
                if ukey:
                    with _fail_lock:
                        _login_fails.pop(ukey, None)
                ck = f"{COOKIE}={token}; {COOKIE_FLAGS}; Max-Age={db.SESSION_DAYS * 86400}"
                Handler.log_fn(f"{ip}  login: {user['username']}")
                return self._json(200, {"user": user}, {"Set-Cookie": ck})

            if path == "/api/register" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                ip = self._ip()
                now = time.time()
                key = f"reg:{ip}"
                with _fail_lock:
                    recent = [t for t in _login_fails.get(key, []) if now - t < 3600]
                    _login_fails[key] = recent
                if len(recent) >= REGISTER_PER_HOUR:
                    return self._json(429, {"error": "Too many new accounts from here. Try again in an hour."})
                b = self._body()
                username = str(b.get("username", "")).strip()
                password = str(b.get("password", ""))
                email = str(b.get("email", "")).strip()
                if not email:
                    return self._json(400, {"error": "Enter your email."})
                if db.email_taken(email):
                    return self._json(400, {"error": "That email already has an account."})
                db.create_user(username, password, username, email)
                with _fail_lock:
                    _login_fails.setdefault(key, []).append(now)
                token, user = db.login(username, password)
                ck = f"{COOKIE}={token}; {COOKIE_FLAGS}; Max-Age={db.SESSION_DAYS * 86400}"
                Handler.log_fn(f"{ip}  new account: {user['username']}")
                return self._json(200, {"user": user}, {"Set-Cookie": ck})

            if path == "/api/logout" and method == "POST":
                if self._same_origin_write():
                    db.logout(self._token())
                return self._json(200, {"ok": True}, {"Set-Cookie": f"{COOKIE}=; {COOKIE_FLAGS}; Max-Age=0"})

            if path == "/api/forgot" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                if not mailer.enabled():
                    return self._json(503, {"error": "Password reset email isn't set up yet."})
                ip = self._ip()
                now = time.time()
                b = self._body()
                email_addr = str(b.get("email", "")).strip()
                if not db.EMAIL_RE.match(email_addr):
                    return self._json(400, {"error": "Enter a valid email address."})
                ip_key = f"fp:{ip}"
                em_key = f"fpe:{email_addr.lower()}"
                day_key = "fp:day"
                with _fail_lock:
                    recent_ip = [t for t in _login_fails.get(ip_key, []) if now - t < 900]
                    recent_em = [t for t in _login_fails.get(em_key, []) if now - t < 3600]
                    recent_day = [t for t in _login_fails.get(day_key, []) if now - t < 86400]
                    _login_fails[ip_key] = recent_ip
                    _login_fails[em_key] = recent_em
                    _login_fails[day_key] = recent_day
                    if len(recent_ip) >= 5 or len(recent_em) >= 3:
                        return self._json(429, {"error": "Too many reset requests. Please wait before trying again."})
                    if len(recent_day) >= 80:
                        return self._json(429, {"error": "Reset emails are temporarily paused. Try again later."})
                    _login_fails.setdefault(ip_key, []).append(now)
                    _login_fails.setdefault(em_key, []).append(now)
                res = db.create_reset_code(email_addr)
                if res:
                    to_email, uname, code = res
                    try:
                        mailer.send_reset_code(to_email, uname, code)
                        with _fail_lock:
                            _login_fails.setdefault(day_key, []).append(now)
                        Handler.log_fn(f"{ip}  reset code sent: {uname}")
                    except mailer.MailError as e:
                        return self._json(502, {"error": str(e)})
                return self._json(200, {"ok": True, "message": "If that email has an account, we sent a 6-digit code."})

            if path == "/api/reset-password" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                ip = self._ip()
                now = time.time()
                key = f"rp:{ip}"
                with _fail_lock:
                    recent = [t for t in _login_fails.get(key, []) if now - t < 900]
                    _login_fails[key] = recent
                if len(recent) >= 10:
                    return self._json(429, {"error": "Too many attempts. Wait 15 minutes and try again."})
                with _fail_lock:
                    _login_fails.setdefault(key, []).append(now)
                b = self._body()
                uname = db.reset_password_with_code(str(b.get("email", "")), str(b.get("code", "")), str(b.get("new", "")))
                Handler.log_fn(f"{ip}  password reset: {uname}")
                return self._json(200, {"ok": True, "username": uname})

            if path == "/api/news" and method == "GET":
                q = urlparse(self.path).query
                data = news.get_news(force="refresh=1" in q)
                return self._json(200, {"items": data["items"], "updated": data["t"], "errors": data["errors"],
                                        "sources": [f["name"] for f in news.FEEDS]})

            if path == "/api/news/img" and method == "GET":
                qs = parse_qs(urlparse(self.path).query)
                link = (qs.get("link") or [""])[0]
                pic = news.picture(link, small=(qs.get("s") or [""])[0] == "1")
                if not pic:
                    return self._send(404, b"No picture", "text/plain", {"Cache-Control": "private, max-age=600"})
                return self._send(200, pic[0], pic[1], {"Cache-Control": "private, max-age=86400"})

            user = self._user()

            if path == "/api/anilist" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                try:
                    status, body = anilist.fetch(b.get("query"), b.get("variables"), bool(b.get("fresh")) and bool(user))
                except anilist.AniListError as e:
                    if e.busy:
                        return self._json(200, {"busy": True, "errors": [{"message": str(e)}]}, {"Cache-Control": "no-store"})
                    return self._json(e.status, {"errors": [{"message": str(e)}], "busy": False})
                return self._send(status, body, headers={"Cache-Control": "no-store"})

            if path == "/api/anilist/share" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                if not user:
                    return self._json(401, {"error": "Sign in first."})
                now = time.time()
                with _share_lock:
                    recent = [t for t in _shares.get(user["id"], []) if t > now - 600]
                    if len(recent) >= SHARE_PER_10MIN:
                        return self._json(429, {"error": "Too many"})
                    _shares[user["id"]] = recent + [now]
                b = self._body()
                try:
                    stored = anilist.share(b.get("query"), b.get("variables"), b.get("answer"), user["id"], self._ip())
                except anilist.AniListError as e:
                    return self._json(e.status, {"error": str(e)})
                return self._json(200, {"ok": True, "stored": stored})

            if not user:
                return self._json(401, {"error": "Sign in first."})

            if path == "/api/me" and method == "GET":
                return self._json(200, {"user": user})

            if path == "/api/stream/search" and method == "GET":
                qs = parse_qs(urlparse(self.path).query)
                try:
                    return self._json(200, {"results": stream.search((qs.get("q") or [""])[0])})
                except stream.StreamError as e:
                    return self._json(e.status, {"error": str(e)})

            if path == "/api/stream/episodes" and method == "GET":
                qs = parse_qs(urlparse(self.path).query)
                try:
                    return self._json(200, {"episodes": stream.episodes((qs.get("id") or [""])[0])})
                except stream.StreamError as e:
                    return self._json(e.status, {"error": str(e)})

            if path == "/api/stream/skip" and method == "GET":
                qs = parse_qs(urlparse(self.path).query)
                try:
                    return self._json(200, {"results": stream.skip_times((qs.get("mal") or [""])[0], (qs.get("ep") or [""])[0])})
                except stream.StreamError as e:
                    return self._json(e.status, {"error": str(e)})

            if path == "/api/stream/resolve" and method == "GET":
                qs = parse_qs(urlparse(self.path).query)
                try:
                    data = stream.resolve(
                        (qs.get("id") or [""])[0],
                        (qs.get("ep") or ["1"])[0],
                        (qs.get("type") or ["sub"])[0],
                        (qs.get("server") or [""])[0],
                        (qs.get("mal") or [""])[0],
                    )
                    return self._json(200, data)
                except stream.StreamError as e:
                    return self._json(e.status, {"error": str(e)})

            if path == "/api/stream/proxy" and method == "GET":
                qs = parse_qs(urlparse(self.path).query)
                kind = (qs.get("t") or ["seg"])[0]
                u_b64 = (qs.get("u") or [""])[0]
                if config.NO_VIDEO_PROXY:
                    raw_url = stream._unb64(u_b64).split("?")[0].lower() if u_b64 else ""
                    if kind not in ("sub", "img") or raw_url.endswith((".m3u8", ".ts", ".m4s", ".mp4", ".mkv", ".webm")):
                        return self._json(403, {"error": "Video proxy is disabled on this server."})
                try:
                    ctype, body, upstream = stream.fetch_proxy(
                        u_b64,
                        (qs.get("ref") or [""])[0],
                        kind,
                    )
                except stream.StreamError as e:
                    return self._json(e.status, {"error": str(e)})
                cache = "private, max-age=3600" if kind == "img" else "no-store"
                if body is not None:
                    return self._send(200, body, ctype, {"Cache-Control": cache})
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for chunk in upstream.iter_content(chunk_size=64 * 1024):
                        if chunk:
                            self.wfile.write(chunk)
                except OSError:
                    pass
                finally:
                    try:
                        upstream.close()
                    except Exception:
                        pass
                return

            if path == "/api/profile" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                return self._json(200, {"user": db.set_profile(user["id"], str(b.get("display_name", "")), b.get("avatar") or None)})

            if path == "/api/password" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                fail_key = f"pw:{user['id']}"
                now = time.time()
                with _fail_lock:
                    recent = [t for t in _login_fails.get(fail_key, []) if now - t < 300]
                    _login_fails[fail_key] = recent
                if len(recent) >= 8:
                    return self._json(429, {"error": "Too many attempts. Wait 5 minutes and try again."})
                b = self._body()
                if not db.change_password(user["id"], str(b.get("old", "")), str(b.get("new", "")), self._token()):
                    with _fail_lock:
                        _login_fails.setdefault(fail_key, []).append(now)
                    return self._json(400, {"error": "Your current password isn't right."})
                Handler.log_fn(f"{self._ip()}  {user['username']} changed their password")
                return self._json(200, {"ok": True})

            if path == "/api/data" and method == "GET":
                doc, updated = db.get_data(user["id"])
                return self._json(200, {"data": doc, "updated": updated})

            if path == "/api/data" and method == "PUT":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                doc = b.get("data")
                if not isinstance(doc, dict) or not isinstance(doc.get("anime"), list):
                    return self._json(400, {"error": "Invalid library data."})
                updated = db.save_data(user["id"], doc, b.get("base"))
                if updated is None:
                    cur_doc, cur_upd = db.get_data(user["id"])
                    return self._json(409, {"error": "Your list changed somewhere else.", "data": cur_doc, "updated": cur_upd})
                return self._json(200, {"updated": updated})

            if path == "/api/kir" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                b = self._body()
                return self._json(200, kir.chat(user, b))

            if path == "/api/kir/stop" and method == "POST":
                if not self._same_origin_write():
                    return self._json(403, {"error": "Bad request"})
                return self._json(200, kir.stop_turn(user, self._body().get("chat_id")))

            if path == "/api/kir/progress" and method == "GET":
                chat_id = (parse_qs(urlparse(self.path).query).get("chat_id") or [""])[0]
                return self._json(200, kir.progress(user, chat_id), {"Cache-Control": "no-store"})

            if path == "/api/kir/status" and method == "GET":
                return self._json(200, kir.status())

            return self._json(404, {"error": "Not found"})
        except db.UserError as e:
            return self._json(400, {"error": str(e)})
        except kir.KirError as e:
            return self._json(502, {"error": str(e)})
        except ConnectionError:
            return
        except (ValueError, json.JSONDecodeError) as e:
            return self._json(400, {"error": str(e) or "Bad request"})
        except Exception:
            Handler.log_fn("ERROR " + traceback.format_exc(limit=3))
            return self._json(500, {"error": "Server error"})


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"
    request_queue_size = 128

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        super().handle_error(request, client_address)


class AnikirServer:

    def __init__(self, log=print):
        self.httpd = None
        self.thread = None
        self.port = None
        Handler.log_fn = log
        anilist.log = log

    @property
    def running(self):
        return self.httpd is not None

    def start(self, port=8000, host="0.0.0.0"):
        if self.httpd:
            return
        self.httpd = _HTTPServer((host, port), Handler)
        self.port = port
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="anikir-http", daemon=True)
        self.thread.start()
        threading.Thread(target=lambda: news.get_news(), name="anikir-news", daemon=True).start()
        anilist.start_warmer()
        dbsync.start(Handler.log_fn)

    def stop(self):
        anilist.stop_warmer()
        dbsync.stop()
        if not self.httpd:
            return
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None
        self.thread = None


def _start_opencode():
    try:
        kir.start()
        print("OpenCode running for KIR", flush=True)
    except kir.KirError as e:
        print(f"OpenCode: {e}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="ANIKIR server (console; online this is what Render runs)")
    ap.add_argument("--port", type=int, default=config.PORT, help="default: PORT, else ANIKIR_PORT, else 8000")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--opencode", action="store_true", default=config.START_OPENCODE,
                    help="also start OpenCode for KIR (default: ANIKIR_OPENCODE)")
    a = ap.parse_args()
    srv = AnikirServer()
    srv.start(a.port, a.host)
    print(f"ANIKIR running on port {a.port} · data: {db.DATA_DIR} · website: {SITE_DIR or 'none (API only)'}", flush=True)
    if a.opencode:
        threading.Thread(target=_start_opencode, name="anikir-opencode", daemon=True).start()
    if not config.TRUST_PROXY:
        print(f"  this PC: http://localhost:{a.port}", flush=True)
        for ip in lan_addresses():
            print(f"  on your network: http://{ip}:{a.port}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    main()
