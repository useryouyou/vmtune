"use strict";
// Virtual machine pages: list, detail (monitor / console / snapshots / hardware / performance / advanced),
// and the schedule page. Uses helpers from index.html: S, api, $, esc, toast, modal, gib, title, dom, diff, load.

const POWER_LABEL={start:"开机",shutdown:"关机",reboot:"重启",force_off:"强制关机",reset:"复位",suspend:"暂停",resume:"恢复"};
const STATE_LABEL={"running":"运行中","shut off":"已关机","paused":"已暂停","in shutdown":"正在关机","pmsuspended":"睡眠","crashed":"崩溃"};
const SUBS=[["monitor","监控"],["console","控制台"],["snap","快照与备份"],["hw","硬件"],["perf","性能与环境"],["adv","高级"]];
let vmSub="monitor", statTimer=null, jobTimer=null, devCache=null;
const fmtB=b=>b>=1073741824?(b/1073741824).toFixed(1)+" GB":b>=1048576?(b/1048576).toFixed(1)+" MB":b>=1024?(b/1024).toFixed(0)+" KB":b+" B";
const fmtRate=b=>fmtB(b)+"/s";
const stTag=d=>`<span class="tag ${d.state==="running"?"run":d.state==="paused"?"warn":""}">${STATE_LABEL[d.state]||esc(d.state)}</span>`;

function powerButtons(d,compact){
  const s=d.state, b=[];
  if(s==="shut off"||s==="crashed")b.push("start");
  if(s==="running")b.push(...(compact?["shutdown","reboot"]:["shutdown","reboot","suspend","force_off"]));
  if(s==="paused")b.push("resume","force_off");
  if(s==="in shutdown")b.push("force_off");
  return b.map(a=>`<button class="btn ${a==="start"?"pri":a==="force_off"?"danger":""}" data-power="${a}" data-u="${d.uuid}">${POWER_LABEL[a]}</button>`).join("");
}

// ------------------------------------------------------------------ list
const HIST={};   // uuid -> recent samples kept across list refreshes, for the sparklines
let LIST_LAST={}; // last rendered list page pieces, for in-place refresh
const OS_ICON={
  win:'<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3 5.5l7.5-1v7H3zM11.5 4.3L21 3v8.5h-9.5zM3 12.5h7.5v7L3 18.5zM11.5 12.5H21V21l-9.5-1.3z"/></svg>',
  lin:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 17l6-6-6-6M12 19h8"/></svg>',
  oth:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 9h6v6H9z"/></svg>'};
const osKind=f=>/win/i.test(f.os_type||"")?"win":/linux|debian|ubuntu/i.test(f.os_type||"")?"lin":"oth";
function spark(vals,color,max){
  if(vals.length<2)return '<svg viewBox="0 0 100 26"></svg>';
  const m=max||Math.max(1,...vals),n=vals.length,pts=vals.map((v,i)=>[(i/(n-1))*100,24-(Math.min(v,m)/m)*22]);
  const d=pts.map((p,i)=>(i?"L":"M")+p[0].toFixed(1)+" "+p[1].toFixed(1)).join("");
  return `<svg viewBox="0 0 100 26" preserveAspectRatio="none"><path d="${d}L100 26L0 26Z" style="fill:${color};opacity:.14"/><path d="${d}" style="fill:none;stroke:${color};stroke-width:1.6px" vector-effect="non-scaling-stroke"/></svg>`;
}
async function vms(){
  clearTimers();
  let st={latest:{}};try{st=await api("api/stats")}catch(e){}
  const list=S.domains.filter(d=>!d.error);
  const pt=x=>({t:x.t,cpu:x.cpu,io:x.rd+x.wr,net:x.rx+x.tx});
  await Promise.all(list.filter(d=>d.state==="running"&&!HIST[d.uuid]).map(async d=>{
    try{const r=await api("api/stats?uuid="+d.uuid);HIST[d.uuid]=r.series.slice(-30).map(pt)}catch(e){}}));
  list.forEach(d=>{const l=st.latest[d.uuid];if(!l)return;const h=HIST[d.uuid]=HIST[d.uuid]||[];
    if(!h.length||h[h.length-1].t!==l.t)h.push(pt(l));if(h.length>30)h.shift()});
  const running=list.filter(d=>d.state==="running");
  const vcpu=running.reduce((a,d)=>a+d.facts.vcpus,0),mem=running.reduce((a,d)=>a+d.facts.memory_mib,0);
  const m=S.host.mem,ncpu=S.host.cpu.cpus.length;
  const cards=list.map(d=>{
    const f=d.facts,l=st.latest[d.uuid],h=HIST[d.uuid]||[],k=osKind(f);
    const cls=d.state==="running"?"on":d.state==="paused"?"pause":"";
    const spec=[`${f.vcpus} vCPU`,gib(f.memory_mib),f.firmware,d.profile?"已绑核":"",f.hostdevs.length?`直通 ${f.hostdevs.length} 个设备`:"",d.autostart?"开机自启":""].filter(Boolean);
    const live=l&&d.state==="running"?`<div class="vmlive">
        <div><div class="k">CPU</div><div class="v">${l.cpu}%</div>${spark(h.map(x=>x.cpu),"var(--accent)",100)}</div>
        <div><div class="k">磁盘</div><div class="v" title="读 ${fmtRate(l.rd)} / 写 ${fmtRate(l.wr)}">${fmtRate(l.rd+l.wr)}</div>${spark(h.map(x=>x.io),"var(--e)")}</div>
        <div><div class="k">网络</div><div class="v" title="收 ${fmtRate(l.rx)} / 发 ${fmtRate(l.tx)}">${fmtRate(l.rx+l.tx)}</div>${spark(h.map(x=>x.net),"var(--warn)")}</div></div>`
      :`<div class="vmoff">${d.state==="running"?"正在采样…":"未运行"}</div>`;
    const shell=`<div class="card vmcard ${cls}" data-key="${d.uuid}"><div class="vmhead"><div class="osic ${k}">${OS_ICON[k]}</div>
        <div class="nm"><a href="#vm/${d.uuid}">${esc(title(d))}</a><div class="row" style="gap:6px;margin-top:2px">${stTag(d)}${d.pending_restart?'<span class="tag warn">待冷启动</span>':""}${(d.ips||[]).map(ip=>`<button class="ipchip" data-copy="${esc(ip)}" title="点击复制" aria-label="复制 IP ${esc(ip)}">${esc(ip)}</button>`).join("")}</div></div></div>
      <div class="vmspec">${spec.map(s=>`<span>${esc(s)}</span>`).join("")}</div><div class="vml">@@LIVE@@</div>
      <div class="vmacts">${powerButtons(d,true)}${d.state==="running"?`<a class="btn" href="#vm/${d.uuid}/console">控制台</a>`:""}<span class="sp"></span><a class="btn ghost" href="#vm/${d.uuid}" title="暂停、强制关机等更多操作在详情页">详情 →</a></div></div>`;
    return {key:d.uuid,shell,live}});
  const swp=m.swap_total?(m.swap_total-m.swap_free)/m.swap_total:0;
  const press=m.available<2048||swp>.85?`<div class="notice warn"><b>宿主机内存吃紧</b>：可用 ${gib(m.available)}，Swap 已用 ${Math.round(swp*100)}%。虚拟机和容器会变慢。到 <a href="#host">宿主机 → 内存去向</a> 看看是谁占得最多；也可以给 Linux 虚拟机开空闲内存回收、开 KSM，或减少同时运行的虚拟机。</div>`:"";
  const top=`<div class="stats">
      <div class="stat"><div class="k">运行中的虚拟机</div><div class="v">${running.length}<small>/ ${list.length} 台</small></div></div>
      <div class="stat"><div class="k">已分配 vCPU</div><div class="v">${vcpu}<small>/ ${ncpu} 个宿主机核心</small></div></div>
      <div class="stat"><div class="k">已分配内存</div><div class="v">${gib(mem)}<small>/ ${gib(m.total)}</small></div></div>
      <div class="stat"><div class="k">宿主机可用内存</div><div class="v" style="color:${m.available<2048?"var(--bad)":m.available<4096?"var(--warn)":"inherit"}">${gib(m.available)}<small>Swap 剩 ${gib(m.swap_free)}</small></div></div></div>
    ${press}<div class="toolbar"><h3>虚拟机</h3><span class="dim">和飞牛「虚拟机」管理的是同一批，两边可以同时使用</span><span class="sp"></span><a class="btn pri" href="#create">＋ 创建虚拟机</a></div>
    ${jobsHtml()}`;
  // Patch in place when the same cards are already on screen, so buttons under the cursor do not flicker
  const main=$("#main"),grid=main.querySelector(":scope > .vmgrid"),keys=cards.map(c=>c.key).join(",");
  if(grid&&LIST_LAST.keys===keys){
    if(LIST_LAST.top!==top)main.querySelector(":scope > .vmtop").innerHTML=top;
    cards.forEach((c,i)=>{const el=grid.children[i];
      if(LIST_LAST.shells[i]!==c.shell){el.outerHTML=c.shell.replace("@@LIVE@@",c.live)}
      else if(LIST_LAST.lives[i]!==c.live){el.querySelector(".vml").innerHTML=c.live}});
  }else{
    main.innerHTML=`<div class="vmtop">${top}</div><div class="grid vmgrid">${cards.map(c=>c.shell.replace("@@LIVE@@",c.live)).join("")}</div>`;
  }
  LIST_LAST={keys,top,shells:cards.map(c=>c.shell),lives:cards.map(c=>c.live)};
  statTimer=setInterval(()=>{if(location.hash.replace("#","")==="vms"&&!document.querySelector(".modal"))refreshList()},6000);
}
document.addEventListener("click",async e=>{const b=e.target.closest("[data-copy]");if(!b)return;e.preventDefault();
  const t=b.dataset.copy;try{await navigator.clipboard.writeText(t);toast("已复制 "+t)}catch(_){
    const i=document.createElement("textarea");i.value=t;document.body.appendChild(i);i.select();try{document.execCommand("copy");toast("已复制 "+t)}catch(__){toast("复制失败，请手动选择："+t,1)}i.remove()}});
async function refreshList(){try{S=await api("api/state");renderHeader();vms()}catch(e){}}
function clearTimers(){if(statTimer){clearInterval(statTimer);statTimer=null}}

function jobsHtml(){
  const js=(S.jobs||[]);if(!js.length)return "";
  if(js.some(j=>j.status==="running"))pollJobs();
  return `<div class="card"><h2>任务</h2>${js.map(j=>`<div class="issue"><div><div class="row"><span class="tag ${j.status==="done"?"run":j.status==="failed"?"bad":"info"}">${{running:"进行中",done:"完成",failed:"失败"}[j.status]}</span><b>${esc(title(dom(j.uuid)||{name:j.uuid}))}</b> ${esc(j.title)}</div>
    <div class="dim">${esc(j.msg||"")}${j.result&&j.result.folder?" 导出到 "+esc(j.result.folder):""}${j.result&&j.result.name&&j.kind==="clone"?" 新虚拟机："+esc(j.result.name):""}</div>
    ${j.status==="running"?`<div class="bar" style="width:260px"><i style="width:${j.progress}%"></i></div>`:""}</div></div>`).join("")}</div>`;
}
function pollJobs(){
  if(jobTimer)return;
  jobTimer=setInterval(async()=>{try{const r=await api("api/jobs");const run=r.items.filter(j=>j.status==="running");
    S.jobs=r.items.filter(j=>j.status==="running"||(j.ended||0)>Date.now()/1000-120);
    const box=document.getElementById("jobsbox");if(box)box.innerHTML=jobsHtml();
    if(!run.length){clearInterval(jobTimer);jobTimer=null;const last=r.items[0];if(last)toast(last.title+(last.status==="done"?" 完成":" 失败："+last.msg),last.status!=="done");await load()}}catch(e){}},2000);
}

// ------------------------------------------------------------------ detail
async function vmDetail(uuid,sub){
  clearTimers();
  const d=dom(uuid);if(!d){$("#main").innerHTML='<div class="card">找不到这台虚拟机。<a href="#vms">返回</a></div>';return}
  vmSub=sub||vmSub;
  $("#main").innerHTML=`<div class="card"><div class="row"><a href="#vms" class="lnk">← 全部虚拟机</a></div>
    <div class="vmhead" style="margin:10px 0 12px"><div class="osic ${osKind(d.facts)}">${OS_ICON[osKind(d.facts)]}</div>
      <div class="nm"><h2 style="margin:0;font-size:18px">${esc(title(d))} ${stTag(d)}${d.pending_restart?'<span class="tag warn">有改动待冷启动生效</span>':""}</h2>
      <div class="dim row" style="gap:6px">${d.facts.vcpus} vCPU · ${gib(d.facts.memory_mib)} · ${esc(d.facts.firmware)} · ${esc(d.name)}${(d.ips||[]).map(ip=>`<button class="ipchip" data-copy="${esc(ip)}" title="点击复制" aria-label="复制 IP ${esc(ip)}">${esc(ip)}</button>`).join("")}</div></div></div>
    <div class="row">${powerButtons(d)}<label class="row" style="margin-left:auto"><input type="checkbox" class="tg" id="autostart" ${d.autostart?"checked":""}> 随 NAS 开机自启（libvirt）</label></div>
    <div class="subnav">${SUBS.map(([k,v])=>`<button class="${k===vmSub?"on":""}" data-sub="${k}">${v}</button>`).join("")}</div></div>
    <div id="jobsbox">${jobsHtml()}</div><div id="sub"></div>`;
  $("#autostart").onchange=async e=>{try{await api("api/autostart",{uuid,on:e.target.checked});toast(e.target.checked?"已设为开机自启":"已取消开机自启")}catch(x){toast(x.message,1);e.target.checked=!e.target.checked}};
  document.querySelectorAll("[data-sub]").forEach(b=>b.onclick=()=>{location.hash="vm/"+uuid+"/"+b.dataset.sub});
  ({monitor:subMonitor,console:subConsole,snap:subSnap,hw:subHw,perf:subPerf,adv:subAdv})[vmSub](d);
}

// ---- monitor
async function subMonitor(d){
  const box=$("#sub");
  const long=window.MON_RANGE==="24h";
  box.innerHTML=`<div class="row" style="margin-bottom:10px"><div class="seg"><button class="btn ${long?"":"pri"}" data-range="10m">最近 10 分钟</button><button class="btn ${long?"pri":""}" data-range="24h">最近 24 小时</button></div>
    <span class="dim" id="m-span"></span></div>
    ${long?`<div class="card"><h2>宿主机 <span class="dim" id="m-host"></span></h2><canvas class="chart" id="c-host"></canvas><div class="dim"><span class="sw a"></span>可用内存 <span class="sw b"></span>已用 Swap（GB）· 用来对照虚拟机变慢时 NAS 是否在缺内存</div></div>`:""}
    <div class="grid2"><div class="card"><h2>CPU <span class="dim" id="m-cpu"></span></h2><canvas class="chart" id="c-cpu"></canvas><div class="dim">${long?'<span class="sw a"></span>每分钟平均 <span class="sw b"></span>每分钟峰值（占全部 vCPU 的百分比）':"占这台虚拟机全部 vCPU 的百分比"}</div></div>
    <div class="card"><h2>内存 <span class="dim" id="m-mem"></span></h2><canvas class="chart" id="c-mem"></canvas><div class="dim" id="m-memnote"></div></div>
    <div class="card"><h2>磁盘 <span class="dim" id="m-disk"></span></h2><canvas class="chart" id="c-disk"></canvas><div class="dim"><span class="sw a"></span>读 <span class="sw b"></span>写</div></div>
    <div class="card"><h2>网络 <span class="dim" id="m-net"></span></h2><canvas class="chart" id="c-net"></canvas><div class="dim"><span class="sw a"></span>收 <span class="sw b"></span>发</div></div></div>
    <div class="card"><h2>系统信息（Guest Agent）</h2><div id="agent" class="dim">读取中…</div></div>`;
  box.querySelectorAll("[data-range]").forEach(b=>b.onclick=()=>{window.MON_RANGE=b.dataset.range;clearTimers();subMonitor(d)});
  const hm=t=>new Date(t*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
  const draw=async()=>{
    if(!document.getElementById("c-cpu"))return clearTimers();
    let r;try{r=await api((long?"api/history?uuid=":"api/stats?uuid=")+d.uuid)}catch(e){return}
    const s=r.series;if(!s.length){$("#m-cpu").textContent=long?"还没有记录：升级后每分钟记一次，过一会儿再看":d.state==="running"?"采样中，几秒后出现…":"虚拟机未运行";return}
    const L=s[s.length-1];
    $("#m-span").textContent=`${hm(s[0].t)} – ${hm(L.t)} · ${s.length} 个点`;
    if(long){
      const h=r.host||[];
      if(h.length&&document.getElementById("c-host")){const G=x=>(x||0)/1024;
        const minA=Math.min(...h.map(x=>x.avail_mib||Infinity)),maxS=Math.max(...h.map(x=>x.swap_mib||0));
        $("#m-host").textContent=`期间可用内存最低 ${gib(minA)} · Swap 最高 ${gib(maxS)}`;
        chart("c-host",[h.map(x=>G(x.avail_mib)),h.map(x=>G(x.swap_mib))])}
      const peak=s.reduce((a,x)=>x.cpu_max>a.cpu_max?x:a,s[0]);
      $("#m-cpu").textContent=`平均 ${(s.reduce((a,x)=>a+x.cpu,0)/s.length).toFixed(1)}% · 峰值 ${peak.cpu_max}%（${hm(peak.t)}）`;
      chart("c-cpu",[s.map(x=>x.cpu),s.map(x=>x.cpu_max)],100);
      $("#m-mem").textContent=`宿主机占用 ${gib(L.rss_mib||0)}`;$("#m-memnote").textContent="每分钟最后一次采样";
      chart("c-mem",[s.map(x=>x.mem_used_mib!=null?x.mem_used_mib:x.rss_mib)]);
      const mx=k=>fmtRate(Math.max(...s.map(x=>x[k]||0)));
      $("#m-disk").textContent=`读峰值 ${mx("rd")} · 写峰值 ${mx("wr")}`;$("#m-net").textContent=`收峰值 ${mx("rx")} · 发峰值 ${mx("tx")}`;
      chart("c-disk",[s.map(x=>x.rd),s.map(x=>x.wr)]);chart("c-net",[s.map(x=>x.rx),s.map(x=>x.tx)]);
      return}
    $("#m-cpu").textContent=L.cpu+"%";
    $("#m-mem").textContent=L.mem_used_mib!=null?`系统内已用 ${gib(L.mem_used_mib)} / ${gib(L.mem_mib)}`:`宿主机占用 ${gib(L.rss_mib)}`;
    $("#m-memnote").textContent=L.mem_used_mib!=null?"来自虚拟机里的内存气球驱动":"虚拟机里没有内存气球服务时，只能看到宿主机为它占用的内存（直通显卡的虚拟机内存会全部锁定）";
    $("#m-disk").textContent=`读 ${fmtRate(L.rd)} · 写 ${fmtRate(L.wr)}`;$("#m-net").textContent=`收 ${fmtRate(L.rx)} · 发 ${fmtRate(L.tx)}`;
    chart("c-cpu",[s.map(x=>x.cpu)],100);
    chart("c-mem",[s.map(x=>x.mem_used_mib!=null?x.mem_used_mib:x.rss_mib)],Math.max(...s.map(x=>x.mem_mib||x.rss_mib||1)));
    chart("c-disk",[s.map(x=>x.rd),s.map(x=>x.wr)]);chart("c-net",[s.map(x=>x.rx),s.map(x=>x.tx)]);
  };
  draw();statTimer=setInterval(()=>{if(!document.querySelector(".modal"))draw()},long?60000:5000);
  if(d.state!=="running"){$("#agent").textContent="虚拟机未运行。";return}
  try{const a=await api("api/agent?uuid="+d.uuid);
    if(a.error){const noCh=!d.facts.hw.agent_channel;
      $("#agent").innerHTML=noCh?`这台虚拟机<b>没有 Guest Agent 通道</b>。到「性能与环境」页添加通道（需冷启动），再在虚拟机里安装 qemu-guest-agent（Windows：virtio-win 光盘里的 guest-agent 安装包；Linux：apt install qemu-guest-agent）。`
        :`通道已配置，但虚拟机里的 guest agent 没有响应：${esc(a.error)}。请确认虚拟机里已安装并启动 qemu-guest-agent 服务。`;return}
    $("#agent").innerHTML=`<div class="kv"><span class="muted">主机名</span><span>${esc(a.hostname)}</span><span class="muted">系统</span><span>${esc(a.os)} ${esc(a.kernel)}</span>
      <span class="muted">IP 地址</span><span>${a.ips.map(i=>esc(i.addr)+" <span class='dim'>("+esc(i.if)+")</span>").join("<br>")||"-"}</span>
      <span class="muted">磁盘空间</span><span>${a.fs.filter(f=>f.total).map(f=>`${esc(f.mount)} ${fmtB(f.used)} / ${fmtB(f.total)}<div class="bar" style="width:220px"><i style="width:${f.used/f.total*100}%"></i></div>`).join("")||"-"}</span></div>
      <div class="row" style="margin-top:10px"><button class="btn" id="fstrim">回收磁盘空间</button><span class="dim">让虚拟机把已删除文件占的空间还给 NAS（TRIM），磁盘镜像文件会变小。可以在「计划任务」里定期执行。</span></div>`;
    $("#fstrim").onclick=async e=>{e.target.disabled=true;e.target.textContent="回收中…";
      try{const r=await api("api/fstrim",{uuid:d.uuid});toast(`完成：磁盘镜像实际占用 ${gib(r.before_mib)} → ${gib(r.after_mib)}`)}catch(x){toast(x.message,1)}
      e.target.disabled=false;e.target.textContent="回收磁盘空间"}}
  catch(e){$("#agent").textContent=e.message}
}
function chart(id,lines,max,slots){
  slots=slots||(window.MON_RANGE==="24h"&&location.hash.includes("/monitor")?Math.max(120,...lines.map(l=>l.length)):120);
  const c=document.getElementById(id);if(!c)return;const w=c.clientWidth,h=c.clientHeight,dpr=window.devicePixelRatio||1;
  c.width=w*dpr;c.height=h*dpr;const g=c.getContext("2d");g.scale(dpr,dpr);g.clearRect(0,0,w,h);
  const cv=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const m=max||Math.max(1,...lines.flat());g.strokeStyle=cv("--line2");g.lineWidth=1;
  for(let i=1;i<4;i++){g.beginPath();g.moveTo(0,h*i/4);g.lineTo(w,h*i/4);g.stroke()}
  const colors=[cv("--accent"),cv("--e")];
  lines.forEach((ln,k)=>{if(!ln.length)return;const xs=ln.map((v,i)=>[w-(ln.length-1-i)*(w/(slots-1)),h-2-(Math.min(v,m)/m)*(h-6)]);
    g.beginPath();xs.forEach(([x,y],i)=>i?g.lineTo(x,y):g.moveTo(x,y));
    g.lineTo(xs[xs.length-1][0],h);g.lineTo(xs[0][0],h);g.closePath();g.globalAlpha=.1;g.fillStyle=colors[k];g.fill();g.globalAlpha=1;
    g.strokeStyle=colors[k];g.lineWidth=1.8;g.lineJoin="round";g.beginPath();xs.forEach(([x,y],i)=>i?g.lineTo(x,y):g.moveTo(x,y));g.stroke()});
  g.fillStyle=cv("--faint");g.font="11px sans-serif";g.fillText(max===100?"100%":(id==="c-mem"?gib(m):id==="c-host"?m.toFixed(1)+" GB":fmtRate(m)),4,12);
}

// ---- console
async function subConsole(d){
  if(!S.console){$("#sub").innerHTML=`<div class="card"><h2>网页控制台</h2><div class="muted">控制台组件（noVNC）还没有装进这个版本的应用。在此之前请用飞牛「虚拟机」里的控制台，或在虚拟机里用远程桌面 / Sunshine / RustDesk。</div></div>`;return}
  if(d.state!=="running"){$("#sub").innerHTML=`<div class="card"><h2>网页控制台</h2><div class="muted">虚拟机未运行。</div></div>`;return}
  const gpu=d.facts.hostdevs.length>0, remote=gpu||osKind(d.facts)==="win";
  const vnc=`<div class="card"><h2>${gpu?"应急画面（VNC）":"网页控制台"}${gpu?'<span class="tag">只显示虚拟显卡，用于开机故障、进系统前</span>':""}</h2>
    <div class="row"><button class="btn" id="cad">发送 Ctrl+Alt+Del</button><button class="btn" id="fs">全屏</button>
    <a class="btn" href="console.html?uuid=${d.uuid}" target="_blank">新窗口打开</a><span class="dim" id="cstat"></span>
    ${gpu?'<span class="sp"></span><button class="btn" id="vncshow">显示画面</button>':""}</div>
    <div id="vncbox">${gpu?"":vncFrame(d)}</div></div>`;
  $("#sub").innerHTML=(remote?`<div class="card" id="stream"><h2>远程连接</h2><div class="empty loading">正在查找虚拟机的 IP 和串流服务…</div></div>`:"")+vnc;
  const wire=()=>{$("#cad").onclick=()=>{const f=$("#cframe");f?f.contentWindow.postMessage({cmd:"cad"},"*"):toast("先点「显示画面」",1)};
    $("#fs").onclick=()=>{const f=$("#cframe");f?f.requestFullscreen():toast("先点「显示画面」",1)}};
  wire();
  if(!remote)return;
  if(gpu)$("#vncshow").onclick=e=>{$("#vncbox").innerHTML=vncFrame(d);e.target.remove()};
  try{const r=await api("api/streaming?uuid="+d.uuid);if(document.getElementById("stream"))$("#stream").innerHTML=streamHtml(d,r)}
  catch(x){if(document.getElementById("stream"))$("#stream").innerHTML=`<h2>远程连接</h2><div class="muted">${esc(x.message)}</div>`}
}
const vncFrame=d=>`<iframe id="cframe" src="console.html?uuid=${d.uuid}&embed=1" style="width:100%;height:72vh;border:1px solid var(--line);border-radius:10px;margin-top:10px;background:#000"></iframe>`;
function streamHtml(d,r){
  const sv=r.services||{},ip=r.ips[0];
  const row=(ok,name,desc,extra)=>`<div class="svc ${ok?"on":""}"><div class="dot"></div><div style="flex:1;min-width:0"><b>${name}</b><div class="dim">${desc}</div></div>${extra||""}</div>`;
  const sun=sv.sunshine, web=r.moonlight_web||"", gpu=d.facts.hostdevs.length>0;
  const open=(href,label,cls)=>`<a class="btn ${cls||""}" href="${esc(href)}" target="_blank" rel="noopener">${label}</a>`;
  return `<h2>远程连接 ${gpu?`<span class="dim">直通的显卡画面不经过 QEMU，VNC 看不到；请用下面的方式连接</span>`:""}</h2>
    <div class="kv" style="margin-bottom:12px"><span class="muted">虚拟机 IP</span><span>${r.ips.length?r.ips.map(i=>`<span class="mono">${esc(i)}</span>`).join("、")+` <span class="dim">（来自${r.source==="agent"?"Guest Agent":"NAS 的 ARP 表"}）</span>`:'<span class="dim">没找到。装好 Guest Agent，或让虚拟机先访问一下 NAS 后再刷新。</span>'}</span></div>
    <div class="svcs">
    ${row(!!sun,"Moonlight ← Sunshine（推荐）",sun?`在电脑、手机或电视上装 Moonlight，添加主机 <span class="mono">${esc(sun)}</span>。显卡渲染、硬件编码，适合游戏和日常使用。`:"没有检测到 Sunshine（端口 47989）。在虚拟机里安装并启动 Sunshine 后刷新。",
      sv.sunshine_web?`<a class="btn" href="https://${esc(sv.sunshine_web)}:47990" target="_blank" rel="noopener">Sunshine 管理页</a>`:"")}
    ${row(!!(web&&sun),"网页版 Moonlight",web?`<span class="mono">${esc(web)}</span>。不用装客户端，和 Moonlight 看的是同一个画面。第一次用要在网页里添加主机${sun?` <span class="mono">${esc(sun)}</span>`:""}并配对。`:"如果你部署了网页版 Moonlight，填上它的地址，这里就会有打开按钮。",
      `${web?open(web,"打开","pri"):""}<button class="btn" id="mwedit">${web?"修改地址":"填写地址"}</button>`)}
    <div class="row" id="mwform" hidden><input type="text" id="mwurl" style="flex:1;min-width:220px" placeholder="https://moonlight.example.com 或 http://NAS的IP:8080" value="${esc(web)}" aria-label="网页版 Moonlight 地址"><button class="btn pri" id="mwsave">保存</button></div>
    ${row(!!sv.rustdesk,"RustDesk",sv.rustdesk?`已开启直连（${esc(sv.rustdesk)}:21118）。在 RustDesk 设置里选硬件编码（NVENC）画质更好。`:"没有检测到 RustDesk 直连端口（21118）。通过 RustDesk 的 ID 连接也可以，这里只检测直连。")}
    ${row(!!sv.rdp,"Windows 远程桌面（RDP）",sv.rdp?`NAS 能连到 <span class="mono">${esc(sv.rdp)}</span>。适合办公和传文件；游戏请用 Moonlight。点「网页打开」，输入 Windows 账号密码就能连，不用装别的应用。`:"没有开启远程桌面（端口 3389）。",
      sv.rdp?open("rdp.html?uuid="+d.uuid,"网页打开","pri"):"")}
    </div>
    ${sun&&sv.rdp?`<div class="notice" style="margin:12px 0 0"><b>RDP 和 Moonlight 不能同时用</b>（Windows 桌面版的限制）。连上 RDP，Moonlight 会退出；RDP 开着时打开 Moonlight，先看到锁屏，输入 Windows 密码后 RDP 自动断开，Moonlight 也会断一次，重新打开就好。两台设备都用 RDP 时，后连的会顶掉先连的。</div>`:""}
    <div class="row" style="margin-top:12px"><button class="btn" id="srefresh">重新检测</button><span class="dim">检测方式：从 NAS 连一下虚拟机的这些端口，不会改动任何东西。</span></div>`;
}
document.addEventListener("click",async e=>{
  if(e.target.id==="mwedit"){const f=$("#mwform");f.hidden=!f.hidden;if(!f.hidden)$("#mwurl").focus();return}
  if(e.target.id!=="mwsave")return;
  const m=location.hash.match(/vm\/([0-9a-f-]{36})/);if(!m)return;
  e.target.disabled=true;
  try{await api("api/moonlight-web",{url:$("#mwurl").value});toast("已保存");const r=await api("api/streaming?uuid="+m[1]);if($("#stream"))$("#stream").innerHTML=streamHtml(dom(m[1]),r)}
  catch(x){toast(x.message,1);e.target.disabled=false}});
document.addEventListener("click",async e=>{if(e.target.id!=="srefresh")return;const m=location.hash.match(/vm\/([0-9a-f-]{36})/);if(!m)return;
  e.target.disabled=true;try{const r=await api("api/streaming?uuid="+m[1]);$("#stream").innerHTML=streamHtml(dom(m[1]),r)}catch(x){toast(x.message,1);e.target.disabled=false}});

// ---- snapshots, clone, export
// ------------------------------------------------ move disks to another volume
function moveCard(d,off){
  const disks=((d.facts||{}).disks||[]).filter(x=>x.device==="disk"&&(x.source||"").startsWith("/"));
  if(!disks.length)return "";
  const here=disks.map(x=>((x.source||"").match(/^\/vol\d+/)||[""])[0]);
  const vols=(S.volumes||[]).filter(v=>v.pool);
  const opts=vols.map(v=>{const m=v.media||{},q=(m.models||[]).some(x=>QLC_RE.test(x)),cur=here.every(h=>h===v.path);
    return `<option value="${esc(v.path)}/vm/pool" ${cur?"disabled":""}>${esc(v.path)}/vm/pool（${esc(m.kind||"未知")}${q?" · QLC":""} · 剩余 ${gib(v.free/1048576)}${cur?" · 当前位置":""}）</option>`}).join("");
  const rows=disks.map(x=>{const m=x.media||{},q=(m.models||[]).some(y=>QLC_RE.test(y));
    return `<label class="row" style="margin:2px 0"><input type="checkbox" class="mvdisk" value="${esc(x.target)}" checked> <b class="mono">${esc(x.target)}</b> <span class="dim mono">${esc(x.source)}</span> <span class="tag ${m.kind==="机械硬盘"||q?"warn":""}">${esc(m.kind||"未知")}${q?" · QLC":""}</span></label>`}).join("");
  return `<div class="card"><h2>移动磁盘到其他存储空间</h2>
    <div class="dim" style="margin-bottom:8px">把磁盘复制到更快的硬盘上，再让这台虚拟机改用新位置。<b>旧磁盘文件保留不删</b>，配置会先备份；出问题时到「备份与日志」恢复这次之前的配置，就会回到旧磁盘。确认新位置正常后，旧文件可以在飞牛「文件管理」里手动删除。</div>
    ${rows}
    <div class="row" style="margin-top:8px">移到 <select id="mvdest"><option value="">选择存储空间</option>${opts}</select>
      格式 <select id="mvfmt"><option value="raw">raw（更快，推荐）</option><option value="qcow2">qcow2（支持快照）</option></select>
      <button class="btn pri" id="mvgo" ${off?"":"disabled"}>开始移动</button></div>
    <div class="dim" style="margin-top:6px">${off?"":"需要先关机。"}raw 读写最快，但不能在本应用里做快照；需要快照就选 qcow2。磁盘里已有的快照不会被复制，要先删掉快照才能移动。飞牛「虚拟机」里删除这台虚拟机时，可能只会删掉旧磁盘，新磁盘要手动删除。</div></div>`;
}
function bindMove(d){
  const b=$("#mvgo");if(!b)return;
  b.onclick=async()=>{const dest=$("#mvdest").value,fmt=$("#mvfmt").value,tg=[...document.querySelectorAll(".mvdisk:checked")].map(x=>x.value);
    if(!dest)return toast("先选择要移到哪个存储空间",1);
    if(!tg.length)return toast("至少选择一块磁盘",1);
    if(!confirm(`把 ${tg.join("、")} 复制到 ${dest}（${fmt}），完成后虚拟机改用新磁盘，旧文件保留。复制期间不要开这台虚拟机。继续？`))return;
    try{await api("api/move",{uuid:d.uuid,dest,format:fmt,targets:tg});toast("开始移动，进度在页面顶部的任务里");await load()}catch(x){toast(x.message,1)}};
}

// ------------------------------------------------ memory: who uses it
const MEMBAR=(v,max)=>`<div class="bar ${v/max>.6?"hot":v/max>.3?"mid":""}" style="width:120px"><i style="width:${Math.min(100,v/max*100)}%"></i></div>`;
async function memCard(el){
  try{
    const r=await api("api/memory"),h=r.host,B=1048576;
    const all=[...r.vms.map(x=>({...x,k:"虚拟机"})),...r.containers.map(x=>({...x,k:"容器"})),...r.services.map(x=>({...x,k:"服务"}))];
    const max=Math.max(1,...all.map(x=>x.mem+x.swap));
    const row=x=>`<tr><td><span class="tag ${x.k==="虚拟机"?"run":x.k==="容器"?"":"warn"}">${x.k}</span> <b>${esc(x.name)}</b>${x.count>1?` <span class="dim">×${x.count}</span>`:""}</td>
      <td>${gib(x.mem/B)}${x.alloc?` <span class="dim">/ 分配 ${gib(x.alloc/B)}</span>`:""}</td>
      <td>${x.swap?`<span class="${x.swap>512*B?"warnc":""}">${gib(x.swap/B)}</span>`:'<span class="dim">0</span>'}</td>
      <td>${MEMBAR(x.mem+x.swap,max)}</td>
      <td class="dim">${x.k==="容器"?(x.limit?"上限 "+gib(x.limit/B):"无上限"):""}</td></tr>`;
    el.innerHTML=`<h2>内存去向 <span class="dim">· 内存 ${gib((h.total-h.available)/B)} / ${gib(h.total/B)} 已用，Swap ${gib(h.swap_used/B)} / ${gib(h.swap_total/B)}</span></h2>
      ${r.tips.map(t=>`<div class="notice warn">${esc(t)}</div>`).join("")}
      <table class="tbl"><tr><th>谁</th><th>占用内存</th><th>被换到 Swap</th><th></th><th></th></tr>${all.sort((a,b)=>b.mem+b.swap-a.mem-a.swap).map(row).join("")}</table>
      <div class="dim" style="margin-top:6px">虚拟机算的是 QEMU 进程实际占用；容器按 cgroup 统计（含它的文件缓存）；「服务」是 NAS 自己的其他进程，按名称合并。只读统计，不会改动任何东西。</div>`;
  }catch(e){el.innerHTML=`<h2>内存去向</h2><div class="muted">${esc(e.message)}</div>`}
}

async function subSnap(d){
  const off=d.state==="shut off";
  $("#sub").innerHTML=`${off?"":`<div class="notice">快照、回滚、克隆和导出都需要先<b>关机</b>（在线快照对直通显卡和 UEFI 虚拟机不可靠）。想定期自动做，可以用「计划任务」里的<b>冷快照</b>：自动关机 → 快照 → 再开机。</div>`}
  <div class="card"><h2>快照</h2><div class="row"><input id="sname" placeholder="快照名称，例如：装驱动前" style="width:240px"><input id="snote" placeholder="备注（可选）" style="width:260px">
    <button class="btn pri" id="screate" ${off?"":"disabled"}>创建快照</button></div>
    <div class="dim" style="margin:6px 0">保存所有 qcow2 磁盘、虚拟机配置、UEFI 变量和 TPM 状态。快照存在磁盘文件内部，会随着后续写入逐渐占用空间。</div><div id="slist">读取中…</div></div>
  <div class="grid2"><div class="card"><h2>克隆</h2><div class="row"><input id="ctitle" placeholder="新虚拟机名称" value="${esc(title(d))} 克隆" style="width:220px">
    <label class="row"><input type="checkbox" id="ckeep"> 保留直通设备</label><button class="btn pri" id="cgo" ${off?"":"disabled"}>开始克隆</button></div>
    <div class="row" style="margin-top:8px">磁盘放到 <select id="cdest"><option value="">和原虚拟机同一位置</option>${(S.volumes||[]).filter(v=>v.pool).map(v=>{const m=v.media||{},q=(m.models||[]).some(x=>QLC_RE.test(x));
      return `<option value="${esc(v.path)}/vm/pool">${esc(v.path)}/vm/pool（${esc(m.kind||"未知")}${q?" · QLC":""} · 剩余 ${gib(v.free/1048576)}）</option>`}).join("")}</select></div>
    <div class="dim" style="margin-top:6px">完整复制磁盘（精简，只占实际数据大小），生成新的 UUID、MAC 地址和 UEFI 变量。默认去掉显卡等直通设备，避免两台抢同一块卡。克隆出的虚拟机只在本应用里显示。</div></div>
  <div class="card"><h2>导出备份</h2><div class="row"><input id="edest" placeholder="/vol3/1000/备份/虚拟机" style="width:260px"><label class="row"><input type="checkbox" id="ecomp"> 压缩</label>
    <button class="btn pri" id="ego" ${off?"":"disabled"}>导出</button></div>
    <div class="dim" style="margin-top:6px">把磁盘（qcow2）、配置 XML、UEFI 变量导出到存储空间里的目录（要先存在）。压缩更省空间但慢很多。</div></div></div>
  ${moveCard(d,off)}`;
  bindMove(d);
  const list=async()=>{const r=await api("api/snapshots?uuid="+d.uuid);
    $("#slist").innerHTML=r.items.length?r.items.map(s=>`<div class="issue"><div><b>${esc(s.name)}</b> <span class="dim">${new Date(s.created*1000).toLocaleString()} · ${s.disks.length} 个磁盘${s.note?" · "+esc(s.note):""}</span></div>
      <div class="acts"><button class="btn" data-srevert="${s.id}" ${off?"":"disabled"}>回滚到这里</button><button class="btn danger" data-sdel="${s.id}" ${off?"":"disabled"}>删除</button></div></div>`).join(""):'<div class="empty">还没有快照。</div>';
    document.querySelectorAll("[data-srevert]").forEach(b=>b.onclick=async()=>{if(!confirm("回滚会让磁盘回到快照时的状态，之后写入的数据会丢失（当前配置会先备份）。继续？"))return;
      try{await api("api/snapshot/revert",{uuid:d.uuid,id:b.dataset.srevert});toast("开始回滚");await load()}catch(x){toast(x.message,1)}});
    document.querySelectorAll("[data-sdel]").forEach(b=>b.onclick=async()=>{if(!confirm("删除这个快照？不影响当前数据，但之后不能再回滚到它。"))return;
      try{await api("api/snapshot/delete",{uuid:d.uuid,id:b.dataset.sdel});toast("已删除");list()}catch(x){toast(x.message,1)}})};
  list().catch(e=>$("#slist").textContent=e.message);
  $("#screate").onclick=async()=>{try{await api("api/snapshot/create",{uuid:d.uuid,name:$("#sname").value,note:$("#snote").value});toast("开始创建快照");await load()}catch(x){toast(x.message,1)}};
  $("#cgo").onclick=async()=>{try{await api("api/clone",{uuid:d.uuid,title:$("#ctitle").value,keep_hostdev:$("#ckeep").checked,dest:$("#cdest").value});toast("开始克隆");await load()}catch(x){toast(x.message,1)}};
  $("#ego").onclick=async()=>{try{await api("api/export",{uuid:d.uuid,dest:$("#edest").value.trim(),compress:$("#ecomp").checked});toast("开始导出");await load()}catch(x){toast(x.message,1)}};
}

// ---- hardware
async function subHw(d){
  const f=d.facts,hw=f.hw,run=d.state==="running";
  $("#sub").innerHTML='<div class="empty loading">读取硬件信息…</div>';
  let dev,di;try{[dev,di]=await Promise.all([devCache?Promise.resolve(devCache):api("api/devices"),api("api/diskinfo?uuid="+d.uuid)]);devCache=dev}catch(e){$("#sub").innerHTML=`<div class="card">${esc(e.message)}</div>`;return}
  const usedPci=new Set(hw.pci),usedUsb=new Set(hw.usb.map(u=>u.vendor.replace("0x","")+":"+u.product.replace("0x","")));
  const owner={};S.domains.forEach(x=>x.facts&&x.facts.hw.pci.forEach(a=>{(owner[a]=owner[a]||[]).push(title(x))}));
  $("#sub").innerHTML=`<div class="card"><h2>CPU 与内存 <span class="tag">需冷启动</span></h2><div class="row">vCPU <input type="number" id="hvc" min="1" max="${S.host.cpu.cpus.length}" value="${f.vcpus}" style="width:70px">
    内存 <input type="number" id="hmem" min="1" step="1" value="${Math.round(f.memory_mib/1024)}" style="width:70px"> GB <button class="btn" id="hcm">应用</button>
    <span class="dim">宿主机共 ${S.host.cpu.cpus.length} 核、${gib(S.host.mem.total)} 内存，可用 ${gib(S.host.mem.available)}</span></div></div>
  <div class="card"><h2>磁盘</h2><table class="tbl"><tr><th>设备</th><th>总线</th><th>文件</th><th>所在硬盘</th><th>容量</th><th>实际占用</th><th>参数</th><th></th></tr>
    ${di.disks.map(x=>{const md=((f.disks.find(y=>y.target===x.target)||{}).media)||null;
      const slow=md&&(md.kind==="机械硬盘"||(md.models||[]).some(m=>QLC_RE.test(m)));
      return `<tr><td>${esc(x.target)}</td><td>${esc(x.bus)}</td><td class="mono" title="${esc(x.source)}">${esc(x.source.split("/").pop()||"-")}</td>
      <td>${md&&md.kind!=="未知"?`<span class="tag ${slow?"warn":""}" title="${esc((md.models||[]).join("、"))}">${esc(md.kind)}${(md.models||[]).some(m=>QLC_RE.test(m))?" · QLC":""}</span>`:'<span class="dim">-</span>'}</td><td>${x.virtual_gib!=null?x.virtual_gib+" GB":x.device}</td><td>${x.actual_gib!=null?x.actual_gib+" GB":""}</td>
      <td class="dim">${x.device==="disk"?[x.cache&&"cache="+x.cache,x.discard&&"discard="+x.discard,x.iothread&&"iothread"].filter(Boolean).join(" "):"光驱"}</td>
      <td>${x.device==="disk"&&x.format==="qcow2"?`<button class="btn" data-grow="${x.target}" data-cur="${x.virtual_gib}">扩容</button>`:""}</td></tr>`}).join("")}</table>
    <div class="row" style="margin-top:10px">新磁盘 <input type="number" id="hdsize" value="64" min="1" style="width:80px"> GB <button class="btn" id="hdadd">添加磁盘</button><span class="dim">${run?"运行中会直接热插入":"下次开机可见"}，放在原磁盘同一目录，精简分配。</span></div></div>
  <div class="card"><h2>网卡 <span class="tag">改动需冷启动</span></h2><table class="tbl"><tr><th>MAC</th><th>连接到</th><th>型号</th><th>VLAN</th><th>多队列</th><th></th></tr>
    ${hw.nics.map(n=>`<tr><td class="mono">${esc(n.mac)}</td><td>${esc(n.source)}${n.ovs?' <span class="tag">OVS</span>':""}${dev.bridges.some(b=>b.name===n.source)?"":' <span class="tag bad">网桥不存在</span>'}</td><td>${esc(n.model)}</td>
      <td><input type="number" min="1" max="4094" value="${esc(n.vlan)}" placeholder="无" style="width:80px" data-vlan="${esc(n.mac)}"></td><td>${esc(n.queues||"1")}</td>
      <td><button class="btn" data-setvlan="${esc(n.mac)}">保存 VLAN</button> <button class="btn danger" data-nicdel="${esc(n.mac)}">删除</button></td></tr>`).join("")}</table>
    <div class="row" style="margin-top:10px">新网卡：<select id="nbr">${dev.bridges.map(b=>`<option>${esc(b.name)}</option>`).join("")}</select> VLAN <input type="number" id="nvlan" min="1" max="4094" placeholder="无" style="width:80px"><button class="btn" id="nadd">添加网卡</button></div></div>
  <div class="card"><h2>PCI 直通 <span class="tag">需冷启动</span></h2><div class="dim" style="margin-bottom:8px">灰色是 NAS 自己在用的设备（硬盘控制器、网卡、核显等），不能直通。同一个 IOMMU 组里的设备要一起直通。</div>
    <table class="tbl"><tr><th>地址</th><th>设备</th><th>驱动</th><th>IOMMU 组</th><th>被谁使用</th><th></th></tr>
    ${dev.pci.filter(p=>!p.protected||usedPci.has(p.addr)).map(p=>`<tr><td class="mono">${p.addr}</td><td>${esc(p.name.replace(/^[^:]*:\s*/,"").slice(0,70))}${p.gpu_vf?' <span class="tag info">虚拟核显</span>':""}</td><td>${esc(p.driver||"-")}</td><td>${esc(p.group)}</td>
      <td>${esc((owner[p.addr]||[]).join("、"))||'<span class="dim">-</span>'}</td>
      <td>${usedPci.has(p.addr)?`<button class="btn danger" data-pcidel="${p.addr}">移除</button>`:`<button class="btn" data-pciadd="${p.addr}">直通给它</button>`}</td></tr>`).join("")}</table>
    <details style="margin-top:8px"><summary class="dim">显示 NAS 自用的 ${dev.pci.filter(p=>p.protected).length} 个设备</summary><div class="dim">${dev.pci.filter(p=>p.protected).map(p=>esc(p.addr+" "+p.driver+" "+p.name.slice(0,60))).join("<br>")}</div></details></div>
  <div class="card"><h2>USB 设备 <span class="tag">${run?"运行中可热插拔":"下次开机生效"}</span></h2><table class="tbl"><tr><th>ID</th><th>设备</th><th></th></tr>
    ${dev.usb.map(u=>{const k=u.vendor+":"+u.product,on=usedUsb.has(k);return `<tr><td class="mono">${k}</td><td>${esc(u.name)}</td><td><button class="btn ${on?"danger":""}" data-usb="${k}" data-on="${on?1:0}">${on?"拔出":"插入虚拟机"}</button></td></tr>`}).join("")}
    ${hw.usb.filter(u=>!dev.usb.some(x=>x.vendor+":"+x.product===u.vendor.replace("0x","")+":"+u.product.replace("0x",""))).map(u=>`<tr><td class="mono">${u.vendor}:${u.product}</td><td class="dim">已配置，但现在没有插在 NAS 上</td><td><button class="btn danger" data-usb="${u.vendor.replace("0x","")}:${u.product.replace("0x","")}" data-on="1">移除</button></td></tr>`).join("")}</table>
    <div class="dim" style="margin-top:6px">插入后宿主机暂时无法使用这个设备（例如 UPS 的 USB 线插给虚拟机后，NAS 就收不到断电信号）。</div></div>`;
  const fixp=async(action,param,msg)=>{try{const r=await api("api/fix",{uuid:d.uuid,action,param});toast((msg||"已写入")+"，备份："+r.backup);devCache=null;await load()}catch(x){toast(x.message,1)}};
  $("#hcm").onclick=async()=>{const v=+$("#hvc").value,m=+$("#hmem").value*1024;
    if(!confirm(`把 vCPU 改为 ${v}、内存改为 ${gib(m)}？冷启动后生效。`))return;
    try{if(v!==f.vcpus)await api("api/fix",{uuid:d.uuid,action:"vcpus",param:v});if(m!==f.memory_mib)await api("api/fix",{uuid:d.uuid,action:"memory",param:m});toast("已写入，冷启动后生效");await load()}catch(x){toast(x.message,1)}};
  document.querySelectorAll("[data-grow]").forEach(b=>b.onclick=async()=>{const n=prompt(`把 ${b.dataset.grow} 扩大到多少 GB？（当前 ${b.dataset.cur} GB，只能扩大）`);if(!n)return;
    try{const r=await api("api/disk/grow",{uuid:d.uuid,target:b.dataset.grow,size_gib:+n});toast(`已扩到 ${r.new_gib} GB。${r.note}`);subHw(d)}catch(x){toast(x.message,1)}});
  $("#hdadd").onclick=async()=>{const n=+$("#hdsize").value;if(!confirm(`新建一块 ${n} GB 的磁盘并挂到「${title(d)}」？`))return;
    try{const r=await api("api/disk/add",{uuid:d.uuid,size_gib:n});toast(`已添加 ${r.target}${r.live?"（已热插入）":""}`);await load()}catch(x){toast(x.message,1)}};
  document.querySelectorAll("[data-setvlan]").forEach(b=>b.onclick=()=>fixp("nic_vlan",{mac:b.dataset.setvlan,vlan:document.querySelector(`[data-vlan="${b.dataset.setvlan}"]`).value},"VLAN 已写入"));
  document.querySelectorAll("[data-nicdel]").forEach(b=>b.onclick=()=>{if(confirm("删除这块网卡？"))fixp("nic_remove",{mac:b.dataset.nicdel},"已删除网卡")});
  $("#nadd").onclick=()=>fixp("nic_add",{bridge:$("#nbr").value,vlan:$("#nvlan").value},"已添加网卡");
  document.querySelectorAll("[data-pciadd]").forEach(b=>b.onclick=async()=>{const o=owner[b.dataset.pciadd];
    if(!confirm(`把 ${b.dataset.pciadd} 直通给「${title(d)}」？${o?"\n它现在配置在「"+o.join("、")+"」上，两台不能同时开机。":""}`))return;
    try{const r=await api("api/pci",{uuid:d.uuid,addr:b.dataset.pciadd});toast("已写入"+(r.warning?"。注意："+r.warning:""),!!r.warning);devCache=null;await load()}catch(x){toast(x.message,1)}});
  document.querySelectorAll("[data-pcidel]").forEach(b=>b.onclick=async()=>{if(!confirm(`从「${title(d)}」移除直通设备 ${b.dataset.pcidel}？`))return;
    try{await api("api/pci",{uuid:d.uuid,addr:b.dataset.pcidel,remove:true});toast("已移除，冷启动后生效");devCache=null;await load()}catch(x){toast(x.message,1)}});
  document.querySelectorAll("[data-usb]").forEach(b=>b.onclick=async()=>{const [v,p]=b.dataset.usb.split(":"),rm=b.dataset.on==="1";
    try{const r=await api("api/usb",{uuid:d.uuid,vendor:v,product:p,remove:rm});toast((rm?"已拔出":"已插入")+(r.live?"":"（下次开机生效）"));await load()}catch(x){toast(x.message,1)}});
}

// ---- performance & realism
function subPerf(d){
  const hw=d.facts.hw,win=d.facts.os_type==="windows";
  const issues=(d.issues||[]).map(i=>issueHtml(i,d)).join("")||'<div class="empty">没有发现问题。</div>';
  $("#sub").innerHTML=`<div class="card"><h2>体检</h2>${issues}</div>
  <div class="card"><h2>性能释放包 ${hw.cache_passthrough&&hw.invtsc?'<span class="tag run">已启用</span>':""}</h2>
    <div class="kv"><span class="muted">CPU 缓存拓扑直通</span><span>${hw.cache_passthrough?"✓":"—"}</span><span class="muted">不变 TSC（invtsc）</span><span>${hw.invtsc?"✓":"—"}</span>
    <span class="muted">KVM 中断控制器</span><span>${hw.ioapic_kvm?"✓":"—"}</span><span class="muted">时钟</span><span>${esc(Object.keys(hw.timers).join(", ")||"默认")}</span>
    <span class="muted">网卡多队列</span><span>${esc(hw.nics.map(n=>n.queues||"1").join(", "))}</span></div>
    <div class="dim" style="margin:8px 0">让虚拟机看到真实的 L1/L2/L3 缓存结构、稳定的高精度时钟，网卡收发分散到多个 vCPU。对游戏帧时间、串流和多线程负载都有帮助。</div>
    <div class="row"><button class="btn" data-preview="${d.uuid}" data-action="perf">预览改动</button><button class="btn pri" data-fix="${d.uuid}" data-action="perf">启用（需冷启动）</button></div></div>
  <div class="card" id="rlcard"></div>`;
  realCard(d);
}
const RLS={};
function realCard(d){
  const hw=d.facts.hw,win=d.facts.os_type==="windows",si=hw.sysinfo||{},on=!!(hw.smbios||hw.kvm_hidden||hw.hypervisor_hidden||hw.disk_ssd||hw.disk_model||hw.balloon==="none");
  if(!RLS[d.uuid]){const rl=rlDefaults(S.host_dmi,true);
    if(hw.smbios==="sysinfo"&&si["system.product"]&&si["system.product"]!==(S.host_dmi||{}).product_name){rl.smbios="custom";
      Object.assign(rl,{sys_vendor:si["system.manufacturer"]||"",product:si["system.product"]||"",board_vendor:si["baseBoard.manufacturer"]||"",board:si["baseBoard.product"]||"",
        bios_vendor:si["bios.vendor"]||"",bios_version:si["bios.version"]||"",bios_date:si["bios.date"]||""})}
    if(hw.disk_model){const [v,...p]=hw.disk_model.split(" ");rl.disk_vendor=v;rl.disk_product=p.join(" ")}else if(on){rl.disk_vendor="";rl.disk_product=""}
    rl.mac_vendor=hw.mac_vendor||"keep";rl.hide_kvm=hw.kvm_hidden;rl.hide_hypervisor=hw.hypervisor_hidden;rl.no_balloon=hw.balloon==="none";if(on)rl.ssd=hw.disk_ssd;
    RLS[d.uuid]=rl}
  const rl=RLS[d.uuid];
  const cur=[hw.smbios==="sysinfo"?esc(((si["system.manufacturer"]||"")+" "+(si["system.product"]||"")).trim()):hw.smbios==="host"?"NAS 主板（QEMU host 模式）":"QEMU 默认",
    hw.disk_model?esc(hw.disk_model):hw.disk_ssd?"SSD":"",hw.mac_vendor?hw.mac_vendor+" MAC":"",hw.kvm_hidden?"已隐藏 KVM":"",hw.hypervisor_hidden?"已隐藏虚拟化标志":"",hw.balloon==="none"?"无内存气球":""].filter(Boolean).join(" · ");
  $("#rlcard").innerHTML=`<h2>真实硬件环境 ${on?'<span class="tag run">已启用</span>':""}</h2>
    <div class="kv" style="margin-bottom:12px"><span class="muted">当前</span><span>${cur}</span>
    <span class="muted">磁盘序列号</span><span>${Object.entries(hw.disk_serials).map(([k,v])=>esc(k)+": "+(esc(v)||"空")).join("，")}</span></div>
    ${rlForm(rl,{dmi:S.host_dmi,scsi:null,nic:hw.nics.length>0,win,existing:true})}
    <div class="row" style="margin-top:10px"><button class="btn" id="realprev" ${rl.enabled?"":"disabled"}>预览改动</button><button class="btn pri" id="realon" ${rl.enabled?"":"disabled"}>写入（需冷启动）</button>
      <button class="btn danger" id="realoff" ${on?"":"disabled"}>恢复 QEMU 默认</button></div>`;
  rlBind(rl,()=>realCard(d));
  const go=async(preview)=>{const e=rlCheck(rl);if(e)return toast(e,1);const param=rlPayload(rl);
    if(preview){try{const r=await api("api/preview",{uuid:d.uuid,action:"realism",param});
      modal(`<h2 style="margin-top:0">改动预览：${esc(title(d))}</h2><div class="dim">序列号每次预览都会重新随机生成。</div><pre class="diff">${diff(r.old,r.new)}</pre><div class="row" style="margin-top:12px;justify-content:flex-end"><button class="btn" data-close>关闭</button></div>`)}catch(x){toast(x.message,1)}return}
    if(!confirm("写入真实硬件环境？冷启动后生效。"+(win?"\nWindows 可能因为主板信息变化要求重新激活。":"")+(param.mac_vendor!=="keep"?"\n网卡 MAC 会改变，IP 可能变化。":"")))return;
    try{const r=await api("api/fix",{uuid:d.uuid,action:"realism",param});toast("已写入，备份："+r.backup);delete RLS[d.uuid];await load()}catch(x){toast(x.message,1)}};
  $("#realprev").onclick=()=>go(true);
  $("#realon").onclick=()=>go(false);
  $("#realoff").onclick=async()=>{if(!confirm("恢复 QEMU 默认硬件信息？磁盘序列号和网卡 MAC 保持不变。"))return;
    try{const r=await api("api/fix",{uuid:d.uuid,action:"unrealism"});toast("已恢复默认，备份："+r.backup);delete RLS[d.uuid];await load()}catch(x){toast(x.message,1)}};
}

// ---- advanced: raw XML
async function subAdv(d){
  $("#sub").innerHTML=`<div class="card"><h2>配置 XML 编辑器</h2><div class="dim" style="margin-bottom:8px">直接编辑 libvirt 配置。保存前会严格校验，并先备份当前配置（在「备份与日志」页可以恢复）。不能修改 uuid 和 name。改动在冷启动后生效。</div>
    <textarea id="xmled" spellcheck="false"></textarea><div class="row" style="margin-top:10px"><button class="btn" id="xdiff">预览差异</button><button class="btn pri" id="xsave">校验并保存</button><button class="btn" id="xreload">重新读取</button></div></div>`;
  let orig="";const rd=async()=>{orig=(await api("api/xml?uuid="+d.uuid)).xml;$("#xmled").value=orig};await rd();
  $("#xreload").onclick=rd;
  $("#xdiff").onclick=()=>modal(`<h2 style="margin-top:0">差异</h2><pre class="diff">${diff(orig,$("#xmled").value)}</pre><div class="row" style="margin-top:12px;justify-content:flex-end"><button class="btn" data-close>关闭</button></div>`);
  $("#xsave").onclick=async()=>{if($("#xmled").value===orig)return toast("没有改动");if(!confirm("保存这份配置？"))return;
    try{const r=await api("api/xml",{uuid:d.uuid,xml:$("#xmled").value});toast("已保存，备份："+r.backup);await load()}catch(x){toast(x.message,1)}};
  const disks=((d.facts||{}).disks||[]).filter(x=>x.device==="disk"&&x.source);
  $("#sub").insertAdjacentHTML("beforeend",`<div class="card"><h2>删除虚拟机</h2><div class="dim" style="margin-bottom:10px">删除配置、UEFI 变量和 TPM 状态，飞牛列表里也会消失。删除前会自动备份配置（在「备份与日志」页可以看到）。需要先关机。</div>
    <button class="btn danger" id="vdel" ${d.state==="shut off"?"":"disabled"}>删除这台虚拟机…</button>${d.state==="shut off"?"":' <span class="dim">先关机才能删除</span>'}</div>`);
  $("#vdel").onclick=()=>{const t=title(d);
    const m=modal(`<h2 style="margin-top:0">删除「${esc(t)}」</h2>
      <label class="row" style="align-items:flex-start"><input type="checkbox" id="ddisk"><span>同时删除它的磁盘文件<div class="dim">${disks.length?disks.map(x=>`<div class="mono">${esc(x.source)}</div>`).join(""):"没有磁盘文件"}还被其他虚拟机使用的磁盘会自动保留。<b>磁盘删除后无法恢复。</b></div></span></label>
      <div style="margin:12px 0 6px">输入名称 <b>${esc(t)}</b> 确认：</div><input id="dconf" style="width:100%" autocomplete="off">
      <div class="row" style="margin-top:14px;justify-content:flex-end"><button class="btn" data-close>取消</button><button class="btn danger" id="dgo" disabled>删除</button></div>`);
    const go=m.querySelector("#dgo"),inp=m.querySelector("#dconf");
    inp.oninput=()=>{go.disabled=inp.value.trim()!==t};
    go.onclick=async()=>{go.disabled=true;
      try{const r=await api("api/delete",{uuid:d.uuid,confirm:inp.value.trim(),delete_disks:m.querySelector("#ddisk").checked});m.remove();
        toast(`已删除「${t}」`+(r.removed.length?`，删了 ${r.removed.length} 个磁盘文件`:"")+(r.kept.length?`；保留：${r.kept.map(k=>k.path.split("/").pop()+"（"+k.why+"）").join("，")}`:""));
        location.hash="vms";await load()}catch(x){toast(x.message,1);go.disabled=false}};
  };
}

// ------------------------------------------------------------------ integrated GPU sharing (host page)
let SRN=0;   // how many VFs the user has picked
async function sriovCard(box){
  let r;try{r=await api("api/sriov")}catch(e){box.innerHTML=`<h2>核显共享（SR-IOV）</h2><div class="muted">${esc(e.message)}</div>`;return}
  if(!box.isConnected)return;
  const ready=r.state==="ready",has=r.state!=="none";
  const line=(ok,k,v)=>`<div class="ck ${ok?"ok":"miss"}"><i aria-hidden="true">${ok?"✓":"✕"}</i><span class="muted">${k}</span><span>${v}</span></div>`;
  const drvOk=ready||r.state==="no_iommu";
  const checks=line(has,"处理器",esc(S.host.cpu.model))+
    (has?line(true,"核显",esc((r.name||"").replace(/^[^:]*:\s*/,"").replace(/^Intel Corporation\s*/,"").slice(0,70)))+
      line(r.total>0,"硬件支持",r.total?`支持，最多 ${r.total} 个虚拟核显`:"不支持 SR-IOV")+
      (r.total?line(drvOk,"驱动",drvOk?esc(r.driver+" "+r.driver_version):`当前的 ${esc(r.driver||"-")} 驱动不支持拆分`)+
        (drvOk?line(ready,"IOMMU",ready?"已开启":"未开启"):""):""):line(false,"核显","没有找到 Intel 核显"));
  const help={none:"需要带 Intel 核显的处理器。如果处理器有核显，请确认 BIOS 里没有关掉它。",
    no_sriov:"这个核显不支持拆分。多数第 12 代及以后的 Intel 核显支持；如果你的型号应该支持，请检查 BIOS 里的 SR-IOV 或 VT-d 选项。",
    no_driver:"硬件支持，只差驱动：先安装第三方驱动 <b>i915-sriov-dkms</b>（在飞牛「应用中心」搜索，没有就看 GitHub 的 strongtz/i915-sriov-dkms），重启 NAS，再回到这里。",
    no_iommu:"请在 BIOS 里打开 VT-d，并在飞牛「虚拟机」设置里开启硬件直通（IOMMU），然后重启 NAS。"}[r.state];
  const vms=S.domains.filter(d=>!d.error),bound={};
  r.vfs.forEach(v=>v.users.forEach(u=>{bound[u.uuid]=v.addr}));
  const used=r.vfs.filter(v=>v.users.length).length;
  if(!SRN||SRN>r.total)SRN=r.num||Math.min(2,r.total);
  const picks=Array.from({length:r.total},(_,i)=>`<label class="chip"><input type="radio" name="srn" value="${i+1}" ${SRN===i+1?"checked":""}>${i+1}</label>`).join("");
  box.innerHTML=`<h2>核显共享（SR-IOV） ${r.num?`<span class="tag run">已开启 ${r.num} 个</span>`:ready?'<span class="tag info">可以开启</span>':'<span class="tag">不可用</span>'}</h2>
    <div class="dim">把 NAS 的 Intel 核显分成几份给虚拟机用。NAS 自己的影视转码和相册照常使用核显。</div>
    ${r.error?`<div class="notice warn" style="margin:10px 0 0">${esc(r.error)}</div>`:""}
    <div class="step"><b class="no">1</b><div><h3>检测这台 NAS</h3><div class="cks">${checks}</div>${help?`<div class="notice warn" style="margin:10px 0 0">${help}</div>`:""}</div></div>
    ${ready?`<div class="step"><b class="no">2</b><div><h3>开启几个</h3><div class="row" role="radiogroup" aria-label="虚拟核显数量">${picks}</div>
      <div class="row" style="margin-top:10px"><button class="btn pri" id="sr_on"></button>${r.num?'<button class="btn danger" id="sr_off">全部关闭</button>':""}</div>
      <div class="dim" style="margin-top:6px">每台虚拟机用一个。它们共享同一块核显的性能，够用就好，不必开满。</div></div></div>
    <div class="step"><b class="no">3</b><div><h3>绑定给虚拟机${r.num?` <span class="dim">已用 ${used} / ${r.num}</span>`:""}</h3>
      ${r.num?vms.map(d=>`<div class="srvm"><div><b>${esc(title(d))}</b> ${stTag(d)}<div class="dim">${bound[d.uuid]?`已绑定 <span class="mono">${esc(bound[d.uuid])}</span>${d.pending_restart?"，完全关机再开机后生效":""}`:"未绑定"}</div></div>
        ${bound[d.uuid]?`<button class="btn danger" data-srdel="${d.uuid}" data-addr="${esc(bound[d.uuid])}">解除</button>`:`<button class="btn pri" data-srbind="${d.uuid}" ${used>=r.num?"disabled":""}>一键绑定</button>`}</div>`).join("")||'<div class="empty">还没有虚拟机。</div>':'<div class="dim">开启后就能在这里绑定。</div>'}</div></div>
    <details class="opt"><summary>使用前请看</summary><div class="muted" style="font-size:13px"><ul class="tips"><li>这是社区维护的实验性驱动，少数机型可能不稳定。第一次开启前，请先保存好虚拟机里的工作。</li>
      <li>绑定后，虚拟机要<b>完全关机再开机</b>。Windows 里装 Intel 官方核显驱动；Linux 里要装同一个 i915-sriov-dkms 驱动。</li>
      <li>虚拟核显没有 HDMI / DP 输出，请用远程桌面或串流看画面。</li><li>改数量时会重新创建全部虚拟核显，所以要先关掉正在使用它们的虚拟机。</li>
      <li>NAS 重启后，本应用会自动恢复同样的数量。</li></ul></div></details>`:""}`;
  if(!ready)return;
  const on=$("#sr_on"),label=()=>{on.textContent=r.num===SRN?`已开启 ${r.num} 个`:r.num?`改为 ${SRN} 个`:`一键开启 ${SRN} 个`;on.disabled=r.num===SRN};label();
  box.querySelectorAll('[name="srn"]').forEach(x=>x.onchange=()=>{SRN=+x.value;label()});
  const act=async(btn,busy,fn,ok)=>{const t=btn.textContent;btn.disabled=true;btn.textContent=busy;
    try{const x=await fn();toast(typeof ok==="function"?ok(x):ok);devCache=null;S=await api("api/state");renderHeader();await sriovCard(box)}catch(e){toast(e.message,1);btn.disabled=false;btn.textContent=t}};
  on.onclick=()=>{if(confirm(r.num?`把虚拟核显从 ${r.num} 个改为 ${SRN} 个？`:`开启 ${SRN} 个虚拟核显？\n\n这个驱动是实验性的，少数机型可能让核显卡住，需要重启 NAS 才能恢复。请先保存好虚拟机里的工作。`))
    act(on,"正在设置…",()=>api("api/sriov",{vfs:SRN}),`已开启 ${SRN} 个虚拟核显`)};
  const off=$("#sr_off");if(off)off.onclick=()=>{if(confirm("关闭全部虚拟核显？"))act(off,"正在关闭…",()=>api("api/sriov",{vfs:0}),"已全部关闭")};
  box.querySelectorAll("[data-srbind]").forEach(b=>b.onclick=()=>{const d=dom(b.dataset.srbind);
    if(confirm(`给「${title(d)}」绑定一个虚拟核显？会先自动备份配置。${d.state==="shut off"?"下次开机生效。":"它正在运行，要完全关机再开机后才生效。"}`))
      act(b,"正在绑定…",()=>api("api/sriov/bind",{uuid:d.uuid}),x=>`已绑定 ${x.addr}`)});
  box.querySelectorAll("[data-srdel]").forEach(b=>b.onclick=()=>{const d=dom(b.dataset.srdel);
    if(confirm(`解除「${title(d)}」的虚拟核显？`))act(b,"正在解除…",()=>api("api/pci",{uuid:d.uuid,addr:b.dataset.addr,remove:true}),"已解除，完全关机后生效")});
}

// ------------------------------------------------------------------ schedule page
async function tasks(){
  clearTimers();
  const r=await api("api/tasks"),A=r.actions,days=["一","二","三","四","五","六","日"];
  const vmOpts=sel=>S.domains.filter(d=>!d.error).map(d=>`<option value="${d.uuid}" ${d.uuid===sel?"selected":""}>${esc(title(d))}</option>`).join("");
  $("#main").innerHTML=`<div class="card"><h2>计划任务</h2><table class="tbl"><tr><th>虚拟机</th><th>动作</th><th>时间</th><th>星期</th><th>上次执行</th><th></th></tr>
    ${r.tasks.map(t=>`<tr><td>${esc(title(dom(t.uuid)||{name:t.uuid}))}</td><td>${esc(A[t.action])}${t.params.keep?` <span class="dim">保留 ${t.params.keep} 个</span>`:""}${t.params.dest?` <span class="dim">→ ${esc(t.params.dest)}</span>`:""}</td><td>${t.time}</td>
      <td>${t.days.map(x=>days[x]).join(" ")}</td><td class="dim">${esc(t.last||"-")}</td><td><label class="row"><input type="checkbox" class="tg" data-ten="${t.id}" ${t.enabled?"checked":""}>启用</label> <button class="btn" data-trun="${t.id}">立即执行</button> <button class="btn danger" data-tdel="${t.id}">删除</button></td></tr>`).join("")||'<tr><td colspan="6" class="empty">还没有任务。</td></tr>'}</table>
    <h2 style="margin-top:16px">新建任务</h2><div class="row"><select id="tvm">${vmOpts()}</select><select id="tact">${Object.entries(A).map(([k,v])=>`<option value="${k}">${v}</option>`).join("")}</select>
      <input type="time" id="ttime" value="04:00"> ${days.map((x,i)=>`<label class="chip"><input type="checkbox" class="tday" value="${i}" checked>${x}</label>`).join("")}</div>
    <div class="row" style="margin-top:8px" id="textra"></div><div class="row" style="margin-top:8px"><button class="btn pri" id="tadd">添加</button></div>
    <div class="dim" style="margin-top:8px">「冷快照 / 冷备份导出」会先正常关机（最多等 5 分钟，不会强制关机）、做完后如果原来是开着的就再开机。<b>执行期间虚拟机会关机，里面正在运行的程序都会停止。</b></div></div>
  <div class="card"><h2>开机顺序</h2><div class="dim" style="margin-bottom:8px">NAS 开机后（15 分钟内）按顺序启动下面的虚拟机，每台之前等待指定秒数。适合"先开路由/DNS 虚拟机，再开其他"。和飞牛自己的"开机自启"不要重复设置同一台。</div>
    <label class="row"><input type="checkbox" class="tg" id="ben" ${r.boot.enabled?"checked":""}> 启用</label><div id="blist"></div>
    <div class="row" style="margin-top:8px"><select id="bvm">${vmOpts()}</select><button class="btn" id="badd">加入</button><button class="btn pri" id="bsave">保存</button></div></div>`;
  const extra=()=>{const a=$("#tact").value;$("#textra").innerHTML=a==="snapshot"?`只保留最近 <input type="number" id="tkeep" value="7" min="0" max="50" style="width:60px"> 个定时快照（0 = 不清理）`
    :a==="export"?`导出到 <input id="tdest" placeholder="/vol3/1000/备份/虚拟机" style="width:260px"> <label class="row"><input type="checkbox" id="tcomp">压缩</label>`:""};
  $("#tact").onchange=extra;extra();
  $("#tadd").onclick=async()=>{const t={uuid:$("#tvm").value,action:$("#tact").value,time:$("#ttime").value,days:[...document.querySelectorAll(".tday:checked")].map(x=>+x.value),enabled:true,
    params:{keep:$("#tkeep")?+$("#tkeep").value:0,dest:$("#tdest")?$("#tdest").value.trim():"",compress:$("#tcomp")?$("#tcomp").checked:false}};
    try{await api("api/tasks/save",{task:t});toast("已添加");tasks()}catch(x){toast(x.message,1)}};
  document.querySelectorAll("[data-tdel]").forEach(b=>b.onclick=async()=>{if(!confirm("删除这个任务？"))return;await api("api/tasks/delete",{id:b.dataset.tdel});tasks()});
  document.querySelectorAll("[data-trun]").forEach(b=>b.onclick=async()=>{if(!confirm("现在就执行这个任务？"))return;try{const x=await api("api/tasks/run",{id:b.dataset.trun});toast(x.skipped?"跳过："+x.skipped:"已开始");await load()}catch(e){toast(e.message,1)}});
  document.querySelectorAll("[data-ten]").forEach(b=>b.onchange=async()=>{const t=r.tasks.find(x=>x.id===b.dataset.ten);t.enabled=b.checked;try{await api("api/tasks/save",{task:t});toast(b.checked?"已启用":"已停用")}catch(e){toast(e.message,1)}});
  let items=JSON.parse(JSON.stringify(r.boot.items));
  const bl=()=>{$("#blist").innerHTML=items.map((it,i)=>`<div class="row" style="margin-top:6px">${i+1}. <b>${esc(title(dom(it.uuid)||{name:it.uuid}))}</b> 之前等待 <input type="number" min="0" max="600" value="${it.delay}" data-bd="${i}" style="width:70px"> 秒
    <button class="btn" data-bup="${i}" ${i?"":"disabled"}>上移</button><button class="btn danger" data-brm="${i}">移除</button></div>`).join("")||'<div class="empty">还没有加入虚拟机。</div>';
    document.querySelectorAll("[data-bd]").forEach(x=>x.onchange=()=>items[+x.dataset.bd].delay=+x.value);
    document.querySelectorAll("[data-bup]").forEach(x=>x.onclick=()=>{const i=+x.dataset.bup;[items[i-1],items[i]]=[items[i],items[i-1]];bl()});
    document.querySelectorAll("[data-brm]").forEach(x=>x.onclick=()=>{items.splice(+x.dataset.brm,1);bl()})};bl();
  $("#badd").onclick=()=>{const u=$("#bvm").value;if(items.some(i=>i.uuid===u))return toast("已经在列表里了");items.push({uuid:u,delay:items.length?30:0});bl()};
  $("#bsave").onclick=async()=>{try{await api("api/boot",{enabled:$("#ben").checked,items});toast("已保存")}catch(x){toast(x.message,1)}};
}

// ------------------------------------------------------------------ realistic hardware form (wizard + VM page)
const DISK_MODELS=[["","不改（QEMU HARDDISK）"],["Samsung|SSD 990 PRO","Samsung SSD 990 PRO"],["Samsung|SSD 870 EVO","Samsung SSD 870 EVO"],
  ["WD|Blue SN580","WD Blue SN580"],["Crucial|CT1000MX500SSD1","Crucial MX500"],["custom","自定义…"]];
const RL_FIELDS=[["sys_vendor","系统厂商"],["product","系统型号"],["board_vendor","主板厂商"],["board","主板型号"],["bios_vendor","BIOS 厂商"],["bios_version","BIOS 版本"],["bios_date","BIOS 日期"]];
const bad=v=>!v||/^default string$|^to be filled/i.test(v);
function rlDefaults(dmi,on){dmi=dmi||{};const g=k=>bad(dmi[k])?"":dmi[k];
  return {enabled:!!on,smbios:"host",sys_vendor:g("sys_vendor"),product:g("product_name"),board_vendor:g("board_vendor"),board:g("board_name"),
    bios_vendor:g("bios_vendor"),bios_version:g("bios_version"),bios_date:g("bios_date"),chassis_vendor:g("chassis_vendor"),
    ssd:true,disk_vendor:"Samsung",disk_product:"SSD 990 PRO",mac_vendor:"intel",hide_kvm:false,hide_hypervisor:false,no_balloon:false}}
function rlCheck(rl){if(!rl.enabled)return "";
  if(rl.smbios==="custom"){if(!rl.sys_vendor.trim()||!rl.product.trim())return "请填写系统厂商和型号";
    for(const [k,l] of RL_FIELDS)if(!/^[\x20-\x7e]*$/.test(rl[k]||""))return l+" 只能用英文、数字和常见符号";
    if(rl.bios_date&&!/^(0[1-9]|1[0-2])\/(0[1-9]|[12]\d|3[01])\/(19|20)\d\d$/.test(rl.bios_date))return "BIOS 日期格式是 月/日/年，例如 11/28/2024"}
  if(rl.disk_vendor.length>8||rl.disk_product.length>16||!/^[\x20-\x7e]*$/.test(rl.disk_vendor+rl.disk_product))return "磁盘厂商最长 8 个字符、型号最长 16 个字符，只能用英文和数字";
  return ""}
function rlSummary(rl){if(!rl.enabled)return '<span class="dim">关闭（显示为 QEMU 虚拟硬件）</span>';
  const a=[rl.smbios==="host"?"NAS 主板信息":rl.smbios==="custom"?esc(rl.sys_vendor+" "+rl.product):"主板不改"];
  if(rl.disk_product)a.push(esc(rl.disk_vendor+" "+rl.disk_product));else if(rl.ssd)a.push("SSD");
  if(rl.mac_vendor!=="keep")a.push(rl.mac_vendor==="intel"?"Intel 网卡 MAC":"Realtek 网卡 MAC");
  if(rl.hide_kvm)a.push("隐藏 KVM");if(rl.hide_hypervisor)a.push("隐藏虚拟化标志");if(rl.no_balloon)a.push("去掉内存气球");
  return a.join(" · ")}
// ctx: {dmi, scsi (bool|null), nic (bool), win (bool), existing (bool)}
function rlForm(rl,ctx){
  const dmi=ctx.dmi||{},host=[dmi.sys_vendor,dmi.product_name].filter(x=>!bad(x)).join(" "),bios=[dmi.bios_vendor,dmi.bios_version,dmi.bios_date].filter(x=>!bad(x)).join(" ");
  const chk=(k,l,dsc)=>`<label class="rlchk"><input type="checkbox" data-r="${k}" ${rl[k]?"checked":""}><span>${l}${dsc?`<br><span class="dim">${dsc}</span>`:""}</span></label>`;
  const dsel=rl._dc?"custom":rl.disk_product?(DISK_MODELS.find(([v])=>v===rl.disk_vendor+"|"+rl.disk_product)?rl.disk_vendor+"|"+rl.disk_product:"custom"):"";
  let h=`<label class="row" style="margin-bottom:12px"><input type="checkbox" class="tg" data-r="enabled" data-rre ${rl.enabled?"checked":""}><b>模拟真实主机</b><span class="dim">让系统里看到的是一台普通电脑，而不是 QEMU 虚拟机</span></label>`;
  if(!rl.enabled)return h+`<div class="dim">关闭时，系统里的主板、BIOS 显示为 QEMU，磁盘显示为 QEMU HARDDISK，网卡 MAC 以 52:54:00 开头。部分软件的授权、驱动安装器、硬件检测或游戏会因此拒绝运行或表现异常。</div>`;
  h+=`<div class="wrow"><label>主板与 BIOS</label><div>
    <label class="row" style="margin-bottom:4px"><input type="radio" name="r_smbios" data-r="smbios" data-rre value="host" ${rl.smbios==="host"?"checked":""}>使用 NAS 真实主板信息 <span class="dim">${esc(host||"读不到")}${bios?" · "+esc(bios):""}</span></label>
    <label class="row" style="margin-bottom:4px"><input type="radio" name="r_smbios" data-r="smbios" data-rre value="custom" ${rl.smbios==="custom"?"checked":""}>自定义</label>
    ${ctx.existing?`<label class="row" style="margin-bottom:4px"><input type="radio" name="r_smbios" data-r="smbios" data-rre value="keep" ${rl.smbios==="keep"?"checked":""}>不改</label>`:""}
    ${rl.smbios==="custom"?`<div class="rlgrid">${RL_FIELDS.map(([k,l])=>`<span class="muted">${l}</span><input data-r="${k}" value="${esc(rl[k]||"")}" maxlength="${k==="bios_date"?10:64}" ${k==="bios_date"?'placeholder="11/28/2024"':""}>`).join("")}</div>`:""}
    <div class="dim" style="margin-top:4px">系统、主板、机箱序列号每台虚拟机单独随机生成。</div></div></div>
  <div class="wrow"><label>磁盘</label><div>${chk("ssd","报告为固态硬盘（SSD）","Windows 会按 SSD 优化，不做碎片整理")}
    ${ctx.scsi===false?'<div class="dim">SATA 总线只能改序列号，型号仍显示 QEMU HARDDISK；要改型号请用 VirtIO SCSI 总线。</div>'
    :`<div class="row">型号 <select data-rdisk>${DISK_MODELS.map(([v,l])=>`<option value="${esc(v)}" ${v===dsel?"selected":""}>${esc(l)}</option>`).join("")}</select></div>
      ${dsel==="custom"?`<div class="row" style="margin-top:6px">厂商 <input data-r="disk_vendor" value="${esc(rl.disk_vendor)}" maxlength="8" style="width:90px"> 型号 <input data-r="disk_product" value="${esc(rl.disk_product)}" maxlength="16" style="width:150px"></div>`:""}
      ${ctx.scsi===null?'<div class="dim" style="margin-top:4px">型号只对 SCSI 磁盘生效。</div>':""}`}
    <div class="dim" style="margin-top:4px">没有序列号的磁盘会自动生成一个。</div></div></div>
  ${ctx.nic?`<div class="wrow"><label>网卡 MAC</label><div><select data-r="mac_vendor">${[["keep","不改（52:54:00 开头）"],["intel","Intel（a0:36:9f 开头）"],["realtek","Realtek（00:e0:4c 开头）"]].map(([v,l])=>`<option value="${v}" ${rl.mac_vendor===v?"selected":""}>${l}</option>`).join("")}</select>
    ${ctx.existing?'<div class="dim" style="margin-top:4px">MAC 变了，路由器分配的 IP 可能会变。</div>':""}</div></div>`:""}
  <div class="wrow"><label>隐藏虚拟化</label><div>
    ${chk("hide_kvm","隐藏 KVM 标识",ctx.win?"程序检测不到 KVM，同时保留 Hyper-V 加速，性能不受影响":"程序检测不到 KVM")}
    ${chk("hide_hypervisor","隐藏「运行在虚拟机中」标志",ctx.win?'<span class="tag warn">会变慢</span> Windows 会停用 Hyper-V 加速，任务管理器不再显示「虚拟机：是」':"清除 CPU 的 hypervisor 标志")}
    ${chk("no_balloon","去掉内存气球设备","真实电脑没有这个设备；去掉后宿主机看不到虚拟机内部的内存用量")}
    <div class="dim">VirtIO 磁盘、网卡在设备管理器里仍显示为 Red Hat 设备；要完全像真实电脑，请用 SATA 磁盘和 e1000e 网卡。部分游戏的反作弊规则禁止在虚拟机中运行，是否违反用户协议请自行判断。</div></div></div>`;
  return h}
function rlBind(rl,rerender){
  document.querySelectorAll("[data-r]").forEach(el=>{const k=el.dataset.r,chg=el.type==="checkbox"||el.type==="radio"||el.tagName==="SELECT";
    el.addEventListener(chg?"change":"input",()=>{if(el.type==="radio"){if(!el.checked)return;rl[k]=el.value}else if(el.type==="checkbox")rl[k]=el.checked;else rl[k]=el.value;
      if(el.dataset.rre!==undefined)rerender()})});
  const ds=document.querySelector("[data-rdisk]");
  if(ds)ds.onchange=()=>{const v=ds.value;rl._dc=v==="custom";
    if(!v){rl.disk_vendor="";rl.disk_product=""}else if(v!=="custom"){[rl.disk_vendor,rl.disk_product]=v.split("|")}
    rerender()};
}
const rlPayload=rl=>{const o=Object.assign({},rl);delete o._dc;o.disk_vendor=o.disk_vendor.trim();o.disk_product=o.disk_product.trim();return o};

// ------------------------------------------------------------------ create wizard (step by step)
const WSTEPS=["基本信息","处理器","存储","网络","真实环境","确认"];
const FW_L={uefi:"UEFI",uefi_secure:"UEFI + 安全启动",bios:"传统 BIOS"};
const PRESET_NAME={win11:"Windows 11",win10:"Windows 10",linux:"Linux",other:"其他系统"};
const PRESET_DESC={win11:"含 Server 2025 · 安全启动 + TPM",win10:"含 Server 2019 / 2022",linux:"Debian、Ubuntu、fnOS 等",other:"传统 BIOS，免驱动设备"};
const PIN_L={none:"不绑定",exclusive:"独占",shared:"共享"};
let W=null, WO=null, wStep=0;

async function createPage(){
  clearTimers();
  $("#main").innerHTML='<div class="empty loading">读取存储空间、ISO 和网桥…</div>';
  try{WO=await api("api/create/options")}catch(e){$("#main").innerHTML='<div class="card">读取失败：'+esc(e.message)+'</div>';return}
  W=null;wStep=0;wDefaults("win11");wRender();
}
function wDefaults(preset){
  const p=WO.presets[preset],d=p.defaults,win=p.os_type==="windows",virtio=WO.isos.find(i=>i.virtio),k=W||{};
  W={title:k.title||"",preset,vcpus:Math.min(d.vcpus,WO.host_cpus),mem:d.mem_mib/1024,firmware:d.firmware,tpm:d.tpm,
    disk_mode:k.disk_mode||"new",pool:k.pool||(WO.pools[0]||{}).path||"",disk_gib:d.disk_gib,disk_path:k.disk_path||"",disk_bus:d.disk_bus,
    iso:k.iso||"",driver_iso:win&&virtio?virtio.path:"",
    bridge:k.bridge!==undefined?k.bridge:((WO.bridges.find(b=>b.ovs)||WO.bridges[0]||{}).name||""),vlan:k.vlan||"",nic_model:d.nic_model,
    pin_mode:k.pin_mode||"none",cores:k.cores||[],emulator:k.emulator||"",perf:true,agent:true,autostart:false,start:false,
    rl:k.rl||rlDefaults(WO.host_dmi,false)};
}
const wWin=()=>WO.presets[W.preset].os_type==="windows";
const wOpt=(k,list)=>`<select data-w="${k}">${list.map(([v,l,t])=>`<option value="${esc(v)}" ${String(W[k])===String(v)?"selected":""}${t?` title="${esc(t)}"`:""}>${esc(l)}</option>`).join("")}</select>`;
const QLC_RE=/SSDPEKNW|SSDPEKNU|QVO|660p|665p/i;
function poolHint(){const p=WO.pools.find(x=>x.path===W.pool);if(!p||!p.media)return "";const m=p.media,md=(m.models||[]).join("、");
  const warn=m.kind==="机械硬盘"?"机械硬盘随机读写慢，系统盘放这里开机和日常操作都会卡，建议只放数据盘。"
    :(m.models||[]).some(x=>QLC_RE.test(x))?"这块是 QLC 闪存，缓存写满或盘快满时会明显变慢，系统盘最好放 TLC 的 NVMe。":"";
  return md||warn?`<div class="dim" style="margin-top:4px">${md?"硬盘："+esc(md)+"。":""}${warn?`<span style="color:var(--warn)">${warn}</span>`:""}</div>`:""}
const wRadio=(k,list,re)=>list.map(([v,l,dsc])=>`<label class="row" style="margin-bottom:4px"><input type="radio" name="w_${k}" data-w="${k}" value="${v}" ${W[k]===v?"checked":""} ${re?"data-re":""}>${l}${dsc?` <span class="dim">${dsc}</span>`:""}</label>`).join("");
const wIsoList=virtio=>[["","（不挂载）"]].concat(WO.isos.filter(i=>virtio?i.virtio:!i.virtio).concat(WO.isos.filter(i=>virtio?!i.virtio:i.virtio))
  .map(i=>[i.path,`${i.name}（${i.gib} GB）`]));

function wRender(){
  const bar=WSTEPS.map((s,i)=>`<div class="wstep ${i===wStep?"on":i<wStep?"done":""}" data-wgo="${i}"><i>${i<wStep?"✓":i+1}</i><span>${s}</span></div>`).join('<div class="wline"></div>');
  $("#main").innerHTML=`<div class="wiz"><div class="card"><div class="row"><a href="#vms" class="lnk">← 全部虚拟机</a><b style="margin-left:6px">创建虚拟机</b></div><div class="wbar">${bar}</div></div>
    <div class="card wbody">${[wBasic,wCpu,wDisk,wNet,wReal,wSum][wStep]()}</div>
    <div class="wfoot"><a class="btn" href="#vms" style="text-decoration:none">取消</a><span style="flex:1"></span>
      ${wStep?'<button class="btn" id="wprev">上一步</button>':""}${wStep<WSTEPS.length-1?'<button class="btn pri" id="wnext">下一步</button>':'<button class="btn pri" id="wgo">创建</button>'}</div></div>`;
  wBind();
}
function wCheck(s){
  if(s===0){if(!W.title.trim())return "请填写名称";if(/[<>&"']/.test(W.title))return "名称不能含 < > & 引号";if(!(W.mem>=0.5))return "内存至少 0.5 GB";
    if(W.tpm&&W.firmware==="bios")return "TPM 需要 UEFI 固件"}
  if(s===1){if(W.pin_mode!=="none"&&!W.cores.length)return "请至少选择一个核心";if(!(W.vcpus>=1&&W.vcpus<=WO.host_cpus))return `vCPU 范围 1-${WO.host_cpus}`}
  if(s===2){if(W.disk_mode==="new"&&!(W.disk_gib>=1))return "请填写磁盘容量";if(W.disk_mode==="new"&&!W.pool)return "没有可用的磁盘位置";
    if(W.disk_mode==="existing"&&!/\.(qcow2|raw|img)$/i.test(W.disk_path.trim()))return "请填写 .qcow2 / .raw / .img 磁盘文件路径"}
  if(s===3&&W.vlan!==""&&!(+W.vlan>=1&&+W.vlan<=4094))return "VLAN 必须是 1-4094";
  if(s===4)return rlCheck(W.rl);
  return "";
}
function wGoto(n){for(let s=wStep;s<n;s++){const e=wCheck(s);if(e){wStep=s;wRender();return toast(e,1)}}wStep=n;wRender();window.scrollTo(0,0)}

// ---- steps
function wBasic(){
  const P=WO.presets;
  return `<h2>基本信息</h2>
  <div class="wrow"><label>名称</label><div><input data-w="title" value="${esc(W.title)}" maxlength="60" placeholder="例如 win11-game" style="width:260px"></div></div>
  <div class="wrow"><label>操作系统</label><div class="tiles">${Object.keys(P).map(k=>`<div class="tile ${k===W.preset?"on":""}" data-preset="${k}"><b>${esc(PRESET_NAME[k]||P[k].label)}</b><span class="dim">${PRESET_DESC[k]||""}</span></div>`).join("")}</div></div>
  <div class="wrow"><label>内存</label><div><input type="number" data-w="mem" data-num min="0.5" step="0.5" value="${W.mem}" style="width:90px"> GB <span class="dim" id="w_memhint"></span></div></div>
  <details class="adv" ${W.firmware!==P[W.preset].defaults.firmware?"open":""}><summary>固件</summary>
    <div class="wrow"><label>启动固件</label><div>${wOpt("firmware",WO.firmwares.map(f=>[f,FW_L[f]]))} <label class="row" style="display:inline-flex;margin-left:10px"><input type="checkbox" data-w="tpm" ${W.tpm?"checked":""}>TPM 2.0</label>
      ${WO.ovmf_ok?"":' <span class="tag bad">宿主机缺少 OVMF 固件</span>'}<div class="dim" style="margin-top:4px">已按所选系统自动设置，一般不用改。</div></div></div></details>`;
}
function wCpu(){
  const T=WO.topo||{p:[],e:[]};
  let grid="";
  if(W.pin_mode!=="none"){
    const use=WO.core_use||{},kind=c=>T.p.includes(c)?"P":T.e.includes(c)?"E":"",all=[...Array(WO.host_cpus).keys()];
    const autoEmu=T.e.filter(c=>!W.cores.includes(c)).slice(0,2),busy=W.cores.filter(c=>(use[c]||[]).length);
    grid=`<div class="wrow"><label>选择核心</label><div><div class="cores">${all.map(c=>{const u=use[c]||[],on=W.cores.includes(c);
        return `<button type="button" class="core ${on?"on":""}" data-core="${c}" title="${esc(u.join("、")||"空闲")}"><b>${kind(c)}${c}</b><span>${u.length?esc(u[0]).slice(0,9)+(u.length>1?"…":""):"空闲"}</span></button>`}).join("")}</div>
      <div class="row" style="margin-top:8px"><button class="btn" data-csel="p">全选性能核</button><button class="btn" data-csel="e">全选能效核</button><button class="btn" data-csel="free">只选空闲核</button><button class="btn" data-csel="none">清空</button></div>
      <div class="dim" style="margin-top:6px">${W.cores.length?`已选 ${W.cores.length} 个：${fmtCpus(W.cores)}`:"还没选核心"}${busy.length?` · <span class="tag warn">${fmtCpus(busy)} 已被其他虚拟机绑定，会分时共享</span>`:""}</div></div></div>
    <details class="adv" ${W.emulator?"open":""}><summary>模拟线程 / IO 线程</summary><div class="wrow"><label>放在核心</label><div><input data-w="emulator" value="${esc(W.emulator)}" placeholder="自动" style="width:120px">
      <span class="dim">留空则自动放在 ${autoEmu.length?fmtCpus(autoEmu):"所选核心"}，不和 vCPU 抢时间</span></div></div></details>`;
  }
  return `<h2>处理器</h2>
  <div class="wrow"><label>绑核方式</label><div>${wRadio("pin_mode",[["none","不绑定","vCPU 在所有核心上浮动"],["exclusive","独占","每个 vCPU 固定一个核心"],["shared","共享","vCPU 在所选核心之间浮动"]],true)}</div></div>
  <div class="wrow"><label>vCPU 数</label><div><input type="number" data-w="vcpus" data-num min="1" max="${WO.host_cpus}" value="${W.pin_mode==="exclusive"?W.cores.length:W.vcpus}" style="width:90px" ${W.pin_mode==="exclusive"?"disabled":""}>
    <span class="dim">${W.pin_mode==="exclusive"?"独占模式下等于所选核心数":`宿主机共 ${WO.host_cpus} 核（性能核 ${fmtCpus(T.p)}${T.e.length?"，能效核 "+fmtCpus(T.e):""}）`}</span></div></div>${grid}
  ${W.pin_mode!=="none"?'<div class="dim">绑核方案存在本应用里，每次开机自动应用，在飞牛里编辑虚拟机也不会丢。绑核不独占核心，NAS 自己的程序照样能用。</div>':""}`;
}
function wDisk(){
  const pools=WO.pools.map(p=>{const m=p.media||{};const k=m.kind&&m.kind!=="未知"?m.kind+(m.disks>1?` ×${m.disks}`:"")+" · ":"";
    return [p.path,`${p.path}（${k}剩余 ${p.free_gib} GB）`,m.models&&m.models.length?m.models.join("、"):""]});
  return `<h2>存储</h2>
  <div class="wrow"><label>系统盘</label><div>${wRadio("disk_mode",[["new","新建磁盘"],["existing","使用已有磁盘文件","直接使用，不复制"]],true)}</div></div>
  ${W.disk_mode==="new"?`<div class="wrow"><label>位置</label><div>${wOpt("pool",pools)}${poolHint()}</div></div>
    <div class="wrow"><label>容量</label><div><input type="number" data-w="disk_gib" data-num min="1" max="16384" value="${W.disk_gib}" style="width:100px"> GB <span class="dim">精简置备，实际占用随写入增长</span></div></div>`
  :`<div class="wrow"><label>文件路径</label><div><input data-w="disk_path" value="${esc(W.disk_path)}" placeholder="/vol3/vm/xxx.qcow2" style="width:100%;max-width:420px"></div></div>`}
  <div class="wrow"><label>安装光盘</label><div>${wOpt("iso",wIsoList(false))}<div class="dim" style="margin-top:4px">扫描了存储空间里 4 层以内的文件夹，共 ${WO.isos.length} 个 ISO。</div></div></div>
  ${wWin()?`<div class="wrow"><label>驱动光盘</label><div>${wOpt("driver_iso",wIsoList(true))}<div class="dim" style="margin-top:4px">VirtIO 磁盘和网卡的 Windows 驱动，安装时加载。</div></div></div>`:""}
  <details class="adv"><summary>磁盘总线</summary><div class="wrow"><label>总线</label><div>${wOpt("disk_bus",[["scsi","VirtIO SCSI（快，推荐）"],["sata","SATA（免驱动，较慢）"]])}</div></div>
    ${wWin()?"":`<div class="wrow"><label>驱动光盘</label><div>${wOpt("driver_iso",wIsoList(true))}</div></div>`}</details>`;
}
function wNet(){
  return `<h2>网络</h2>
  <div class="wrow"><label>网桥</label><div>${wOpt("bridge",[["","不接网络"]].concat(WO.bridges.map(b=>[b.name,b.name+(b.ovs?"（飞牛默认网桥）":"")])))}</div></div>
  <div class="wrow"><label>VLAN</label><div><input type="number" data-w="vlan" min="1" max="4094" value="${esc(W.vlan)}" placeholder="不使用" style="width:100px"></div></div>
  <details class="adv"><summary>网卡型号</summary><div class="wrow"><label>型号</label><div>${wOpt("nic_model",[["virtio","VirtIO（快，Windows 需驱动）"],["e1000e","Intel e1000e（免驱动）"]])}</div></div></details>`;
}
function wReal(){
  return `<h2>真实环境</h2>${rlForm(W.rl,{dmi:WO.host_dmi,scsi:W.disk_bus==="scsi",nic:!!W.bridge,win:wWin(),existing:false})}`;
}
function wSum(){
  const P=WO.presets[W.preset],iso=p=>p?esc(p.split("/").pop()):'<span class="dim">无</span>',ed=s=>`<a class="lnk" href="javascript:void 0" data-wgo="${s}">修改</a>`;
  const pin=W.pin_mode==="none"?"不绑定":`${PIN_L[W.pin_mode]}，核心 ${fmtCpus(W.cores)}`;
  const rows=[["名称",esc(W.title),0],["系统",esc(PRESET_NAME[W.preset]||P.label),0],["内存",W.mem+" GB",0],["固件",FW_L[W.firmware]+(W.tpm?" + TPM 2.0":""),0],
    ["处理器",`${W.pin_mode==="exclusive"?W.cores.length:W.vcpus} vCPU · ${pin}`,1],
    ["系统盘",W.disk_mode==="new"?`新建 ${W.disk_gib} GB · ${esc(W.pool)} · ${W.disk_bus==="scsi"?"VirtIO SCSI":"SATA"}`:`已有 ${esc(W.disk_path)}`,2],
    ["光盘",`安装 ${iso(W.iso)}${W.driver_iso?" · 驱动 "+iso(W.driver_iso):""}`,2],
    ["网络",W.bridge?`${esc(W.bridge)}${W.vlan?" · VLAN "+esc(W.vlan):""} · ${W.nic_model==="virtio"?"VirtIO":"e1000e"}`:"不接网络",3],
    ["真实环境",rlSummary(W.rl),4]];
  return `<h2>确认</h2><table class="sumt">${rows.map(([k,v,s])=>`<tr><td>${k}</td><td>${v}</td><td style="text-align:right">${ed(s)}</td></tr>`).join("")}</table>
  <h3 style="margin:18px 0 8px">增强选项</h3>
  <label class="row"><input type="checkbox" data-w="perf" ${W.perf?"checked":""}>性能释放包 <span class="dim">缓存拓扑直通、invtsc、KVM 中断控制器、多队列网卡、精确时钟</span></label>
  <label class="row"><input type="checkbox" data-w="agent" ${W.agent?"checked":""}>Guest Agent 通道 <span class="dim">装好 qemu-guest-agent 后可看 IP、正常关机</span></label>
  <label class="row"><input type="checkbox" data-w="autostart" ${W.autostart?"checked":""}>飞牛开机自启</label>
  <label class="row"><input type="checkbox" data-w="start" ${W.start?"checked":""}>创建后立即开机</label>
  <div style="margin-top:12px"><button class="btn" id="wprev_xml">预览配置 XML</button></div>`;
}

// ---- events
function wSpec(){return {title:W.title.trim(),preset:W.preset,vcpus:W.pin_mode==="exclusive"?W.cores.length:W.vcpus,mem_mib:Math.round(W.mem*1024),
  disk_mode:W.disk_mode,pool:W.pool,disk_gib:W.disk_gib,disk_path:W.disk_path.trim(),disk_bus:W.disk_bus,iso:W.iso,driver_iso:W.driver_iso,
  firmware:W.firmware,tpm:W.tpm,bridge:W.bridge,vlan:String(W.vlan||""),nic_model:W.nic_model,pin_mode:W.pin_mode,cores:W.cores.slice().sort((a,b)=>a-b),
  emulator:W.emulator.trim(),perf:W.perf,agent:W.agent,autostart:W.autostart,start:W.start,
  realism:W.rl.enabled?rlPayload(W.rl):null}}
function wMemHint(){const h=$("#w_memhint");if(!h)return;const a=S.host.mem.available;
  h.innerHTML=`宿主机当前可用 ${gib(a)}`+(W.mem*1024>a?' <span class="tag bad">超过可用内存，开机后会挤占其他服务</span>':"")}
function wBind(){
  document.querySelectorAll("[data-w]").forEach(el=>{
    const k=el.dataset.w,chg=el.type==="checkbox"||el.type==="radio"||el.tagName==="SELECT";
    el.addEventListener(chg?"change":"input",()=>{
      if(el.type==="radio"){if(!el.checked)return;W[k]=el.value}else if(el.type==="checkbox")W[k]=el.checked;
      else W[k]=el.dataset.num!==undefined?+el.value:el.value;
      if(k==="firmware"&&W.firmware==="bios"){W.tpm=false;wRender();return}
      if(el.dataset.re!==undefined||k==="pool")wRender();else if(k==="mem")wMemHint()})});
  wMemHint();
  if(wStep===4)rlBind(W.rl,wRender);
  document.querySelectorAll("[data-preset]").forEach(t=>t.onclick=()=>{wDefaults(t.dataset.preset);wRender()});
  document.querySelectorAll("[data-wgo]").forEach(t=>t.onclick=()=>{const n=+t.dataset.wgo;if(n<wStep){wStep=n;wRender()}else if(n>wStep)wGoto(n)});
  document.querySelectorAll("[data-core]").forEach(b=>b.onclick=()=>{const c=+b.dataset.core,i=W.cores.indexOf(c);i<0?W.cores.push(c):W.cores.splice(i,1);wRender()});
  document.querySelectorAll("[data-csel]").forEach(b=>b.onclick=()=>{const T=WO.topo,k=b.dataset.csel,use=WO.core_use||{};
    W.cores=k==="p"?T.p.slice():k==="e"?T.e.slice():k==="free"?[...Array(WO.host_cpus).keys()].filter(c=>!(use[c]||[]).length):[];wRender()});
  const nx=$("#wnext"),pv=$("#wprev"),go=$("#wgo"),px=$("#wprev_xml");
  if(nx)nx.onclick=()=>wGoto(wStep+1);
  if(pv)pv.onclick=()=>{wStep--;wRender()};
  if(px)px.onclick=async()=>{try{const r=await api("api/create/preview",{spec:wSpec()});
    modal(`<h2 style="margin-top:0">将要创建的配置</h2><div class="dim">内部名 ${esc(r.name)} · 磁盘 ${esc(r.disk)}（内部名和 UUID 每次预览都会重新生成）</div>
      ${r.pin?`<div class="dim">绑核：${r.pin.vcpus.map((c,i)=>"v"+i+"→"+fmtCpus(c)).join("  ")}；模拟线程 / IO 线程→${fmtCpus(r.pin.emulator)}</div>`:""}
      <pre class="diff">${esc(r.xml)}</pre><div class="row" style="margin-top:12px;justify-content:flex-end"><button class="btn" data-close>关闭</button></div>`)}catch(x){toast(x.message,1)}};
  if(go)go.onclick=wCreate;
}
async function wCreate(){
  for(let s=0;s<WSTEPS.length-1;s++){const e=wCheck(s);if(e){wStep=s;wRender();return toast(e,1)}}
  const s=wSpec();
  if(!confirm(`创建虚拟机「${s.title}」？\n${s.disk_mode==="new"?"会在 "+s.pool+" 新建 "+s.disk_gib+" GB 磁盘":"使用已有磁盘 "+s.disk_path}`))return;
  $("#wgo").disabled=true;
  try{const r=await api("api/create",{spec:s});await load();
    const win=wWin();
    modal(`<h2 style="margin-top:0">已创建「${esc(s.title)}」</h2>${r.warning?`<div class="notice">${esc(r.warning)}</div>`:""}
      <div class="kv"><span class="muted">内部名</span><span class="mono">${esc(r.name)}</span><span class="muted">磁盘</span><span class="mono">${esc(r.disk)}</span><span class="muted">状态</span><span>${r.started?"已开机":"未开机"}</span>
      ${r.pinned?`<span class="muted">绑核</span><span>${r.pinned.vcpus.map((c,i)=>"v"+i+"→"+fmtCpus(c)).join("  ")}；模拟线程→${fmtCpus(r.pinned.emulator)}</span>`:""}</div>
      <h3>接下来</h3><ol style="line-height:1.8;margin:0;padding-left:20px">
      <li>${r.started?"":"开机，然后"}在本应用或飞牛「虚拟机」里打开它的控制台装系统。</li>
      ${win?`<li>看到 "Press any key to boot from CD" 时尽快在控制台里按一个键。</li>
      ${s.disk_bus==="scsi"?'<li>选择安装位置时看不到磁盘：点「加载驱动程序」→ 浏览驱动光盘 → <span class="mono">vioscsi\\w11\\amd64</span>（Win10 选 w10）。</li>':""}
      ${s.nic_model==="virtio"?'<li>装好后网卡没驱动：运行驱动光盘里的 <span class="mono">virtio-win-guest-tools.exe</span>，网卡、显示、Guest Agent 一次装齐。</li>':""}`
      :'<li>装好系统后运行 <span class="mono">sudo apt install qemu-guest-agent</span>，以后就能正常关机、显示 IP。</li>'}
      <li>装完系统后可以在「硬件」页弹出安装光盘。</li></ol>
      <div class="row" style="margin-top:14px;justify-content:flex-end"><a class="btn" href="#vms" style="text-decoration:none" data-close>返回列表</a><a class="btn pri" href="#vm/${r.uuid}" style="text-decoration:none" data-close>打开它</a></div>`);
  }catch(x){toast(x.message,1);const g=$("#wgo");if(g)g.disabled=false}
}

// power buttons work everywhere
document.addEventListener("click",async e=>{
  const b=e.target.closest("[data-power]");if(!b)return;
  const d=dom(b.dataset.u),a=b.dataset.power;
  const warn={force_off:"强制关机相当于直接拔电源，没保存的数据会丢失。",reset:"复位相当于按重启键，没保存的数据会丢失。"}[a]||"";
  if((warn||a!=="start"&&a!=="resume")&&!confirm(`${POWER_LABEL[a]}「${title(d)}」？${warn?"\n"+warn:""}`))return;
  b.disabled=true;try{await api("api/power",{uuid:d.uuid,action:a});toast(`已发送：${POWER_LABEL[a]}`);setTimeout(load,1500)}catch(x){toast(x.message,1)}b.disabled=false;
});
