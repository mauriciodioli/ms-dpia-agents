import * as T from './vendor/three.module.min.js';

const spacing = 3.8;
const clamp = T.MathUtils.clamp;
const $ = id => document.getElementById(id);

function surface(w,h,paint) {
  const paper = document.createElement('canvas');
  paper.width=w; paper.height=h;
  paint(paper.getContext('2d'),w,h);
  const texture = new T.CanvasTexture(paper);
  texture.colorSpace = T.SRGBColorSpace;
  texture.anisotropy = 8;
  return texture;
}

function timber(c,w,h) {
  const gradient = c.createLinearGradient(0,0,w,0);
  gradient.addColorStop(0,'#805134');
  gradient.addColorStop(.45,'#ad7550');
  gradient.addColorStop(1,'#865539');
  c.fillStyle=gradient; c.fillRect(0,0,w,h);
  for(let i=0;i<650;i++){
    const x=i*w/650;
    c.strokeStyle=i%3?'#3b1a0a26':'#ffce8a33';
    c.lineWidth=.5+(i%6)*.28;
    c.beginPath(); c.moveTo(x,0);
    c.bezierCurveTo(x+Math.sin(i*.08)*12,h*.35,x+Math.cos(i*.05)*9,h*.76,x,h);
    c.stroke();
  }
}

function corridor(rooms,roleOf) {
  const scene=new T.Scene(), targets=[], doors=[];
  const materials=new Map(), cube=new T.BoxGeometry(), plane=new T.PlaneGeometry();
  const length=Math.ceil(rooms.length/2)*spacing+3;
  const wood=surface(512,1024,timber);
  const wall=surface(512,512,(c,w,h)=>{
    const light=c.createRadialGradient(w/2,40,4,w/2,40,h);
    light.addColorStop(0,'#fff9e6'); light.addColorStop(.56,'#e1dacc'); light.addColorStop(1,'#aba49d');
    c.fillStyle=light;c.fillRect(0,0,w,h);
  });
  const floor=surface(1024,1024,(c,w,h)=>{
    const grad=c.createLinearGradient(0,0,w,0);
    for(const [x,color] of [[0,'#655749'],[.09,'#b1a698'],[.3,'#d7cdbf'],[.5,'#e4dbce'],[.7,'#d7cdbf'],[.91,'#b1a698'],[1,'#655749']])grad.addColorStop(x,color);
    c.fillStyle=grad;c.fillRect(0,0,w,h);
    for(let i=0;i<35000;i++){
      c.fillStyle=i%2?'#ffffff24':'#64422616';
      c.fillRect((i*131.41)%w,(i*i*.379)%h,2,2);
    }
    for(let i=0;i<4;i++){
      c.fillStyle='#594d403d'; c.fillRect(i*w/4,0,2,h);c.fillRect(0,i*h/4,w,2);
    }
    for(const x of [115,909]){
      c.fillStyle='#695442';c.fillRect(x-5,0,10,h);
      c.fillStyle='#f9cf89';c.fillRect(x-2,0,4,h);
    }
  });
  function mesh(geo,parent,x,y,z,w,h,d,finish,rotation=0){
    if(!materials.has(finish))materials.set(finish,new T.MeshBasicMaterial(finish.isTexture?{map:finish}:{color:finish}));
    const m=new T.Mesh(geo,materials.get(finish));
    m.position.set(x,y,z);m.scale.set(w,h,d);m.rotation.y=rotation;parent.add(m);
    return m;
  }
  const box=(...args)=>mesh(cube,...args);
  const dark='#28292c', gold='#c6a575';
  const face=(parent,x,y,z,w,h,map,rot=0)=>mesh(plane,parent,x,y,z,w,h,1,map,rot);
  const rows=Math.ceil(rooms.length/2);
  for(let j=-1;j<=rows;j++){
    const z=-j*spacing;
    face(scene,0,0,z,4,spacing,floor).rotation.x=-Math.PI/2;
    box(scene,0,3.04,z,4,.08,spacing,'#ded8ce');
    for(const side of [-1,1]){
      const root=new T.Group();
      root.position.set(side*2,0,z);root.rotation.y=-side*Math.PI/2;scene.add(root);
      face(root,0,1.5,0,spacing,3,wall);
      box(root,0,.07,.03,spacing,.14,.06,dark);
      box(root,0,2.91,.042,spacing,.17,.085,'#695443');
      box(root,0,2.83,.08,spacing,.025,.06,'#fff1c8');
      box(root,1.85,1.45,.02,.018,2.9,.05,'#b5a997');
      box(scene,side*1.14,2.992,z,.14,.018,spacing,'#9b8064');
      box(scene,side*1.14,2.98,z,.082,.018,spacing,'#fffbe8');
      const index=2*j+(side===1?1:0);
      if(j<0||index>=rooms.length)continue;
      const room=rooms[index], accent=roleOf(room).color;
      // Door and sidelight sit in the same local coordinates on either wall.
      box(root,0,1.23,.07,1.62,2.46,.14,dark);
      box(root,0,1.18,.15,1.43,2.36,.055,wood);
      for(const x of [-.64,.64])box(root,x,1.18,.18,.012,2.36,.01,gold);
      for(const y of [.24,1.92])box(root,0,y,.18,1.28,.012,.01,gold);
      box(root,.49,1.05,.2,.11,.44,.055,dark);
      box(root,.40,1.08,.26,.27,.04,.08,gold);
      box(root,-1.23,1.31,.04,.68,2.28,.08,dark);
      box(root,-1.23,1.31,.09,.59,2.17,.03,'#a1b9bd');
      for(let k=0;k<8;k++)box(root,-1.23,.97+k*.093,.11,.59,.041,.01,'#dbe1db');
      box(root,1.21,1.44,.05,.22,.33,.06,dark);
      box(root,1.21,1.53,.09,.14,.025,.01,accent);
      const plaque=surface(1024,320,(c,w,h)=>{
        c.fillStyle='#252932';c.fillRect(0,0,w,h);
        c.strokeStyle='#e6c692';c.lineWidth=7;c.strokeRect(10,10,w-20,h-20);
        c.fillStyle=accent;c.fillRect(38,42,18,236);
        c.fillStyle='#f4d5a5';c.font='bold 59px Arial';c.fillText((room.point||'DPIA')+'   /   '+String(index+1).padStart(2,'0'),95,102,880);
        c.fillStyle='white';c.font='bold 114px Arial';c.fillText(room.name||'Sala',90,244,room.hours?738:884);
        if(room.hours){
          c.strokeStyle=room.hours.active?'#80efc0':room.schedule?'#ffce87':'#ced4df';
          c.lineWidth=10;c.lineCap='round';
          c.beginPath();c.arc(915,202,48,0,Math.PI*2);c.stroke();
          c.beginPath();c.moveTo(915,172);c.lineTo(915,202);c.lineTo(939,215);c.stroke();
        }
      });
      // Projecting wayfinding sign faces approaching visitors; matching plaque on door.
      const plate=face(root,0,1.58,.19,1.14,.36,plaque);
      const blade=face(root,side*.8,2.25,.84,1.20,.375,plaque,side*Math.PI/2);
      box(root,side*.8,2.47,.73,.045,.07,1.46,dark);
      box(root,side*.8,2.48,1.43,.045,.08,.04,gold);
      const target=box(root,0,1.22,.17,1.68,2.48,.01,dark);
      target.material=new T.MeshBasicMaterial({visible:false});
      for(const m of [target,plate,blade]){m.userData.room=room;targets.push(m);}
      doors.push(room);
    }
    box(scene,0,2.992,z,.77,.02,1.85,'#bdb3a3');
    box(scene,0,2.973,z,.70,.02,1.78,'#fffef3');
    box(scene,0,2.995,z+1.89,4,.012,.016,'#bcb2a4');
  }
  box(scene,0,1.5,-length,4,3,.12,'#273540');
  for(let i=0;i<36;i++)box(scene,-1.95+i*.11,1.5,-length+.08,.042,3,.08,wood);
  face(scene,0,1.55,-length+.15,2.25,.85,surface(768,288,(c,w,h)=>{
    c.fillStyle='#25323b';c.fillRect(0,0,w,h);c.fillStyle='#f9dbab';c.font='bold 158px Arial';c.textAlign='center';c.fillText('DPIA',384,200);
  }));
  return {scene,targets,doors,dispose(){
    cube.dispose();plane.dispose();
    for(const m of materials.values()){m.map?.dispose();m.dispose();}
    for(const m of targets)if(m.geometry===cube)m.material.dispose();
  }};
}

export function createWalk(renderer,roleOf,select,openPc,reduced,room3d={}) {
  const camera=new T.PerspectiveCamera(64,1,.04,150);
  const ray=new T.Raycaster(), panel=$('walkPanel'), area=$('walkArea');
  let hall, signature, current=null, row=0, position=0, yaw=0, start, dirty=true, lastTime=0, lastWidth=0;
  let sellers=null, parentRoom=null, mainRooms=[];
  const isSales=()=>current?.role==='ventas' && room3d.salesEnabled();
  const maxRow=()=>Math.ceil(hall.doors.length/2)-1;
  function refresh(){
    dirty=true;
    $('walkHall').hidden=!!current;
    $('walkInside').hidden=!current;
    $('walkTitle').textContent=current?.point ? current.point+' · '+current.seller : current?.name || (sellers?'Boxes de vendedores':'Pasillo');
    if(current && sellers){
      const name=document.createElement('button');
      name.type='button';
      name.textContent=current.point+' · '+current.seller;
      name.textContent+='  ◷';
      name.title='Editar nombre y horarios';
      name.onclick=()=>room3d.sales.rename(current);
      $('walkTitle').replaceChildren(name);
    }
    $('salesReturn').hidden=!sellers;
    $('salesDoor').hidden=!isSales();
    $('walkComputer').textContent=sellers?'Auditar actividad':'Computadora';
    $('walkExit').textContent=sellers?'Volver a boxes':'Volver al pasillo';
    $('walkBoard').hidden=!!sellers;
    $('walkPrev').disabled=row===0;
    $('walkNext').disabled=row>=maxRow();
    $('walkLevel').textContent=(row+1)+' / '+(maxRow()+1);
    area.value=current?.key||'';
    $('walkHint').textContent=current?'Tocá la computadora, la pizarra o al agente para ver sus tareas. Arrastrá para mirar.':'Tocá una puerta o elegí un área';
  }
  function visitBoxes(parent,boxes,key){
    parentRoom=parent;sellers=boxes;row=position=0;
    sync(mainRooms);
    enter(boxes.find(b=>b.key===key)||null);
  }
  function returnToSales(){
    const parent=parentRoom;
    sellers=parentRoom=null;
    sync(mainRooms);enter(parent);
  }
  $('sellerEdit').onclose=()=>{if(sellers)sync(mainRooms);};
  $('salesReturn').onclick=returnToSales;
  $('salesDoor').onclick=()=>room3d.sales.boxes();
  function move(delta){
    row=clamp(row+delta,0,maxRow());refresh();
  }
  function enter(room){
    current=room; yaw=0;
    if(room)row=Math.floor(hall.doors.indexOf(room)/2);
    position=row;
    select(sellers?parentRoom.key:room?.key||null);
    room3d.sales.show(isSales()||room?.role==='sales-box'?room:null);
    refresh();
    if(sellers)$('walkHint').textContent=room?'Tocá el nombre para editar horarios, el monitor para abrir Ventas o al vendedor para auditar.':'Tocá el reloj para ver horarios o el nombre para entrar.';
    panel.focus({preventScroll:true});
  }
  let lastMinute=-1;
  function sync(rooms){
    mainRooms=rooms;
    if(sellers){
      rooms=sellers;
      const minute=Math.floor(Date.now()/60000);
      if(minute!==lastMinute || rooms.some(r=>r.hoursFor!==r.schedule || !r.hours)){
        lastMinute=minute;
        for(const r of rooms){
          r.hours=room3d.sales.availability(r.schedule);
          r.hoursFor=r.schedule;
        }
      }
    }
    const key=JSON.stringify(rooms.map(r=>[r.key,r.name,r.role,r.color,r.hours]));
    if(signature===key)return;
    signature=key;hall?.dispose();hall=corridor(rooms,roleOf);
    area.replaceChildren(new Option(sellers?'Elegir vendedor…':'Ir a un área…',''),...rooms.map(r=>new Option(r.point?r.point+' · '+r.seller:r.name,r.key)));
    row=Math.min(row,maxRow());position=row;
    current=rooms.find(r=>r.key===current?.key)||null;
    refresh();
  }
  function aim(e){
    const r=panel.getBoundingClientRect();
    ray.setFromCamera({x:2*(e.clientX-r.left)/r.width-1,y:1-2*(e.clientY-r.top)/r.height},camera);
  }
  function hit(e){
    aim(e);
    const match=ray.intersectObjects(hall.targets,false)[0];
    if(!match)return null;
    const {object,uv}=match, room=object.userData.room;
    // Ambas placas usan la misma textura. El margen facilita tocar el reloj.
    const clock=room.hours && object.material.visible && uv.x>.81 && uv.y<.72;
    return {room,clock};
  }
  // Dentro de una sala: qué se tocó (agente, pizarra o computadora).
  function hitInside(e){
    const targets=room3d.hits?.()||[];
    if(!targets.length)return null;
    aim(e);
    return ray.intersectObjects(targets,false)[0]?.object.userData.hit||null;
  }
  $('walkPrev').onclick=()=>move(-1);
  $('walkNext').onclick=()=>move(1);
  $('walkExit').onclick=()=>enter(null);
  $('walkBoard').onclick=()=>openPc(current.key,'board');
  $('walkComputer').onclick=()=>sellers?room3d.sales.open(current.key):openPc(current.key);
  area.onchange=()=>enter(hall.doors.find(r=>r.key===area.value)||null);
  panel.onkeydown=e=>{
    if(e.target!==panel)return;
    if(e.key==='Escape'){current?enter(null):sellers?returnToSales():$('walkMap').click();return;}
    if(current&&['c','C','p','P','n','N'].includes(e.key)){
      const kind={c:'pc',p:'board',n:'person'}[e.key.toLowerCase()];
      room3d.onHit?.(kind,current);e.preventDefault();return;
    }
    if(!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key))return;
    e.preventDefault();
    if(current){yaw=clamp(yaw+(e.key==='ArrowRight' ? .2 : -.2),-1.25,1.25);dirty=true;}
    else if(e.key==='ArrowUp'||e.key==='ArrowDown')move(e.key==='ArrowUp'?1:-1);
    else {const door=hall.doors[row*2+Number(e.key==='ArrowRight')];if(door)enter(door);}
  };
  let wheelTime=-Infinity;
  panel.addEventListener('wheel',e=>{
    if(current||e.target!==panel||e.ctrlKey)return;
    e.preventDefault();
    if(Math.abs(e.deltaY)>2 && e.timeStamp-wheelTime>270){move(Math.sign(e.deltaY));wheelTime=e.timeStamp;}
  },{passive:false});
  panel.onpointerdown=e=>{
    if(e.target!==panel)return;
    panel.setPointerCapture(e.pointerId);
    start={x:e.clientX,y:e.clientY,yaw};
  };
  panel.onpointermove=e=>{
    if(current&&start){yaw=clamp(start.yaw+(start.x-e.clientX)*.004,-1.25,1.25);dirty=true;}
    if(e.target!==panel)return;
    if(current)panel.style.cursor=start?'grabbing':(room3d.overChat?.(e)||hitInside(e))?'pointer':'grab';
    else panel.style.cursor=hit(e)?'pointer':'default';
  };
  panel.onpointercancel=()=>{start=null;};
  panel.onpointerup=e=>{
    if(!start)return;
    const dx=e.clientX-start.x,dy=e.clientY-start.y;start=null;
    if(current){
      if(Math.hypot(dx,dy)>12)return;
      if(room3d.onTap?.(e,current))return;
      const target=hitInside(e);
      if(target)room3d.onHit?.(target.kind,target.kind==='pc' && sellers ? parentRoom : current);
      return;
    }
    if(Math.abs(dy)>36)move(dy<0?1:-1);
    else if(Math.abs(dx)<12){
      const target=hit(e);
      if(target?.clock)room3d.sales.rename(target.room);
      else if(target)enter(target.room);
    }
  };
  return {
    sync,visitBoxes,inSales:()=>!!sellers||isSales(),
    reset(){room3d.sales.show(null);sellers=parentRoom=current=null;row=position=yaw=0;dirty=true;signature=null;},
    render(canvas,t){
      const ratio=canvas.width/canvas.height;
      if(camera.aspect!==ratio || canvas.width!==lastWidth)dirty=true;
      lastWidth=canvas.width;
      camera.aspect=ratio;
      camera.fov=current?clamp(94/ratio,63,94):clamp(85/ratio,60,106);
      camera.updateProjectionMatrix();
      if(current){
        camera.position.set(1.42,1.64,5.9);
        camera.rotation.set(-.08,-.36+yaw,0,'YXZ');
        return {room:current,camera,salesDoor:isSales()};
      }
      const dt=clamp(t-lastTime,0,65);lastTime=t;
      const moving=position!==row;
      if(!dirty&&!moving)return null;
      position=reduced.matches||Math.abs(row-position)<.002?row:T.MathUtils.lerp(position,row,1-Math.exp(-dt/95));
      const distance=Math.max(3.12,2.16/(ratio*Math.tan(camera.fov*Math.PI/360))+.76);
      camera.position.set(0,1.58,distance-position*spacing);
      camera.rotation.set(-.035,0,0);
      const width=Math.min(canvas.width,1800), height=Math.round(width/ratio);
      if(renderer.domElement.width!==width||renderer.domElement.height!==height)renderer.setSize(width,height,false);
      renderer.render(hall.scene,camera);
      dirty=false;
      return null;
    }
  };
}
