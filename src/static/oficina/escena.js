import * as T from './vendor/three.module.min.js';

export function createOffice(canvas, paintSign) {
  const renderer = new T.WebGLRenderer({ alpha:true, antialias:true });
  const layer = renderer.domElement;
  layer.className = 'office-render';
  layer.setAttribute('aria-hidden','true');
  canvas.before(layer);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = T.PCFSoftShadowMap;
  const scene = new T.Scene(), camera = new T.OrthographicCamera(-1,1,1,-1,.1,180);
  const sun = new T.DirectionalLight(0xffedcf,2.25);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048,2048);
  sun.shadow.normalBias = .018;
  sun.shadow.bias = -.00025;
  scene.add(sun,sun.target,new T.HemisphereLight(0xfffaff,0xb0a1c2,1.85));
  const cube = new T.BoxGeometry(), globe = new T.SphereGeometry(.5,16,12);
  const cylinder = new T.CylinderGeometry(.5,.43,1,16);
  const matte = new T.MeshStandardMaterial({roughness:.72});
  const luminous = new T.MeshBasicMaterial();
  const glass = new T.MeshPhongMaterial({transparent:true,opacity:.32,depthWrite:false,shininess:90});
  const batches = new Map(), actors = [], boards = [];
  // Zonas tocables en la visita a una sala: agente, pizarra y computadora.
  const hits = [], hitMaterial = new T.MeshBasicMaterial({visible:false});
  let chatWorld = null;
  function hit(kind,b,x,y,z,w,h,d){
    const m=new T.Mesh(cube,hitMaterial);
    m.position.set(b.x0+x,y,b.y0+z);m.scale.set(w,h,d);m.updateMatrixWorld();
    m.userData.hit={kind,key:b.room.key};
    scene.add(m);hits.push(m);
  }
  const boardPlane = new T.PlaneGeometry(1,1);
  let signature, origin, last = -Infinity;
  const ink='#293040', brass='#c18a48', oak='#bf8659', white='#f6efe3';
  function part(geometry,x,y,z,w,h,d,color,rx=0,ry=0,rz=0,material=matte) {
    const obj = new T.Object3D();
    obj.position.set(origin.x0+x,y,origin.y0+z);
    obj.scale.set(w,h,d);
    obj.rotation.set(rx,ry,rz);
    obj.updateMatrix();
    const key = geometry.id+'-'+material.id;
    if (!batches.has(key)) batches.set(key,{geometry,material,items:[]});
    batches.get(key).items.push({obj,color});
    return obj;
  }
  const box=(...a)=>part(cube,...a), ball=(...a)=>part(globe,...a), pot=(...a)=>part(cylinder,...a);
  function plant(x,z,s) {
    pot(x,.29*s,z,.6*s,.58*s,.6*s,white);
    pot(x,.58*s,z,.54*s,.025,.54*s,'#48372b');
    for(let i=0;i<13;i++){
      const a=i*2.4, r=(.1+i*.019)*s;
      ball(x+r*Math.cos(a),(.99+i%4*.11)*s,z+r*Math.sin(a),.22*s,(.94-i*.024)*s,.13*s,
        ['#1a6149','#39845b','#80a95a'][i%3],0,-a,-.25-i*.065);
    }
  }
  const signs = [];
  const face = new T.PlaneGeometry(2.12,.54);
  const link = new T.TorusGeometry(.026,.008,5,10);
  function wallSign(b) {
    // All parts use room coordinates, with the printed face parallel to the back wall.
    const x = 2.45, y = 1.94;
    if(b.room.role==='sales-box') hit('seller-name',b,x,y,.245,2.16,.58,.04);
    box(x,y,.19,2.16,.58,.1,'#915531');
    for (const side of [-1,1]) {
      const hook = x+side*.84;
      ball(hook,2.42,.19,.085,.085,.09,ink);
      for (let i=0;i<5;i++) {
        part(link,hook,2.4-i*.043,.19,1,1.34,1,0,i%2 ? 1.05 : 0,0,'#554334');
      }
    }
    const map = new T.CanvasTexture(paintSign(b.room.name));
    map.colorSpace = T.SRGBColorSpace;
    map.anisotropy = Math.min(8,renderer.capabilities.getMaxAnisotropy());
    const sign = new T.Mesh(face,new T.MeshBasicMaterial({map}));
    sign.position.set(b.x0+x,y,b.y0+.245);
    sign.name = 'roomSign-' + b.room.key;
    scene.add(sign);
    signs.push(sign);
  }
  function room(b,i,accent,inside) {
    origin=b;
    wallSign(b);
    const role=b.room.role, executive=role==='gerencia', reception=role==='recepcion';
    const wood=executive?'#714431':oak;
    box(3,-.17,3,6.06,.3,6.06,'#484055');
    box(3,-.065,3,6.08,.055,6.08,brass);
    for(let j=0;j<20;j++) for(let k=0;k<3;k++){
      const split=j%2 ? [0,1.2,3.8,6] : [0,2.3,4.7,6];
      box((split[k]+split[k+1])/2,0,j*.3+.15,split[k+1]-split[k]-.012,.048,.29,
        ['#d7b898','#e1bf9c','#dbb792','#debfa6'][(j*7+k*3)%4]);
    }
    // Acoustic wall, timber battens and a glazed corner with a clerestory.
    box(.02,1.22,3,.14,2.45,6,white);
    box(.11,1.27,2.08,.08,2.29,3.9,accent);
    for(let k=0;k<13;k++) box(.14,1.23,4.1+k*.15,.12,2.45,.082,wood);
    box(.14,.11,3,.1,.17,6,ink);
    box(3,1.18,.04,6,2.3,.04,'#a6dbed',0,0,0,glass);
    for(let k=0;k<=5;k++) box(k*1.18+.05,1.2,.04,.062,2.4,.09,ink);
    for(const y of [.1,1.92,2.39]) box(3,y,.04,6,.077,.105,ink);
    box(3,.19,.09,6,.32,.16,'#e5ded2');
    box(3,2.46,.04,6,.09,.16,brass);
    box(.02,2.46,3,.18,.09,6,brass);
    // Storage and framed wall display.
    box(.48,.44,2.13,.7,.84,3.26,wood);
    box(.49,.89,2.13,.76,.08,3.32,white);
    for(let j=0;j<4;j++){
      box(.84,.46,.932+j*.8,.045,.69,.77,'#ede3d2');
      box(.88,.68,.94+j*.8,.04,.035,.23,brass);
    }
    box(.19,1.66,2,.1,1.23,2.45,ink);
    if(withBoards){
      // Pizarra de la etapa: una textura que pinta oficina.js con las tareas de la sala.
      const paper=document.createElement('canvas');
      paper.width=512; paper.height=244;
      const texture=new T.CanvasTexture(paper);
      texture.colorSpace=T.SRGBColorSpace;
      texture.anisotropy=4;
      const mesh=new T.Mesh(boardPlane,new T.MeshBasicMaterial({map:texture}));
      mesh.position.set(b.x0+.255,1.66,b.y0+2);
      mesh.rotation.y=Math.PI/2;
      mesh.scale.set(2.31,1.1,1);
      scene.add(mesh);
      boards.push({room:b.room,paper,ctx:paper.getContext('2d'),texture,mesh});
    } else box(.25,1.66,2,.04,1.1,2.31,'#eef5fa',0,0,0,luminous);
    for(let j=0;j<8&&!withBoards;j++){
      const h=.14+((j*7+i)%5)*.11+j*.036;
      box(.28,1.23+h/2,1.12+j*.245,.02,h,.145,j%3?accent:brass);
    }
    for(let j=0;j<6;j++){
      const h=.26+j%3*.065;
      box(.55,.93+h/2,3+j*.09,.36,h,.08,[ink,accent,brass][j%3]);
    }
    plant(.65,5.25,1.14); plant(5.43,.68,.87);
    box(3.43,.046,3.08,3.68,.035,3.08,'#ece2d4');
    box(3.43,.07,3.08,3.52,.022,2.91,executive?'#495166':'#9daeb4');
    for(let j=0;j<7;j++) box(3.43,.085,1.75+j*.061,3.5,.008,.017,white);
    if(inside?.salesDoor){
      // Acceso en la pared derecha, hacia el pasillo de puntos de venta.
      box(5.9,1.21,2.52,.13,2.42,1.72,ink);
      box(5.82,1.15,2.52,.06,2.3,1.57,wood);
      for(const z of [1.84,3.2])box(5.775,1.15,z,.026,2.3,.022,brass);
      box(5.76,1.04,3.05,.05,.35,.1,ink);
      box(5.69,1.08,2.96,.14,.04,.28,brass);
      const map=new T.CanvasTexture(paintSign('Vendedores'));
      map.colorSpace=T.SRGBColorSpace;
      map.anisotropy=8;
      const plaque=new T.Mesh(face,new T.MeshBasicMaterial({map}));
      plaque.scale.setScalar(.68);plaque.rotation.y=-Math.PI/2;
      plaque.position.set(5.76,2.09,2.52);
      scene.add(plaque);signs.push(plaque);
      hit('sales-door',b,5.75,1.2,2.52,.16,2.42,1.72);
    } else if(reception || executive){
      box(5.48,.37,4.48,.88,.53,2.22,ink);
      box(5.86,.8,4.48,.22,.93,2.22,'#476273');
      for(const z of [3.97,4.99]) {
        box(5.4,.66,z,.74,.19,.98,'#7794a0');
        ball(5.66,.98,z,.32,.7,.91,'#92acb2',0,0,-.17);
      }
      pot(4.38,.35,4.7,.1,.66,.1,ink); pot(4.38,.7,4.7,.81,.065,.81,wood);
      pot(4.38,.82,4.7,.19,.2,.19,white);
    } else {
      box(5.47,.53,1.97,.78,1,1.42,white);
      box(5.47,1.05,1.97,.83,.08,1.48,wood);
      box(5.48,1.32,1.97,.62,.48,.84,ink);
      box(5.48,1.59,1.97,.53,.065,.72,white);
      box(5.48,1.26,2.4,.46,.09,.025,'#131522');
    }
    // Desk faces the open side of the room.
    for(const x of [2.05,4.38]) for(const z of [2.77,3.73]) box(x,.55,z,.085,1,.085,ink);
    box(3.22,1.05,3.25,2.78,.13,1.28,wood);
    box(3.22,.93,3.78,2.58,.075,.08,brass);
    if(reception) box(3.22,.58,3.77,2.64,.91,.11,white);
    box(2.33,.53,3.25,.62,.88,.92,white);
    for(let j=0;j<3;j++) box(2.33,.28+j*.26,3.72,.38,.04,.05,brass);
    box(3.15,1.13,3.08,.94,.045,.32,ink);
    for(let j=0;j<4;j++) box(3.15,1.156,2.96+j*.07,.83,.008,.026,'#788591');
    pot(2.22,1.26,3.12,.23,.29,.23,white);
    pot(2.22,1.41,3.12,.19,.012,.19,'#513224');
    const dual=role==='auditoria'||role==='ventas';
    const monitors=inside ? (dual?[3.14,4.01]:[3.65]) : (dual?[2.77,3.85]:[3.55]);
    const mw=inside ? .82 : 1.04, mh=inside ? .5 : .68, my=inside ? 1.57 : 1.72;
    for(const x of monitors){
      box(x,1.14,3.61,.46,.06,.33,ink);
      box(x,1.38,3.61,.095,.46,.09,ink);
      box(x,my,3.57,mw,mh,.09,ink);
      box(x,my,3.515,mw-.07,mh-.09,.018,'#83ecff',0,0,0,luminous);
      box(x,my+.05,3.624,.13,.06,.01,'#c7cfdf');
    }
    if(inside){
      for(const x of monitors) hit('pc',b,x,my,3.57,mw+.12,mh+.3,.32);
      hit('person',b,3,1.25,2.38,1.05,2.4,1.05);
      hit('board',b,.27,1.66,2,.12,1.25,2.45);
      chatWorld=new T.Vector3(b.x0+monitors[0],my+mh/2+.16,b.y0+3.55);
    }
    const led=box(3.22,1.05,3.899,2.72,.036,.018,accent,0,0,0,luminous);
    // Seated operator with separate joints, hair, headset and chair.
    const skin=['#d99b73','#965737','#efbd94','#b67552'][i%4], hair=['#41251e','#261c24','#954e31'][i%3];
    pot(3,.4,2.29,.12,.67,.12,ink);
    for(let k=0;k<5;k++) box(3,.16,2.29,.94,.065,.074,ink,0,k*.63);
    ball(3,.69,2.29,.89,.24,.89,ink);
    ball(3,1.17,1.97,.88,1.14,.24,ink);
    ball(3,1.24,2.35,.72,1.02,.52,accent);
    pot(3,1.73,2.36,.24,.33,.24,skin);
    ball(3,2,2.39,.55,.68,.55,skin);
    ball(3,2.15,2.32,.61,.49,.59,hair);
    if(i%2===0) ball(3,2.27,2.06,.36,.38,.38,hair);
    if(inside){
      ball(3,1.97,2.66,.068,.074,.065,skin);
      ball(3,1.89,2.646,.107,.019,.018,'#7c3e32');
      for(const side of [-1,1]){
        ball(3+side*.105,2.083,2.628,.094,.018,.023,hair,0,0,side*.08);
        ball(3+side*.099,2.03,2.661,.012,.014,.012,white);
      }
    }
    const hands=[];
    for(const side of [-1,1]){
      const x=3+side*.31;
      ball(3+side*.104,2.02,2.646,.046,.054,.03,ink);
      ball(3+side*.28,2.03,2.38,.123,.23,.22,ink);
      ball(3+side*.18,.82,2.65,.32,.32,.84,ink);
      ball(3+side*.18,.49,2.97,.26,.81,.25,ink);
      ball(3+side*.18,.19,3.08,.29,.2,.48,'#29212a');
      ball(x,1.35,2.46,.24,.62,.25,accent,-.28);
      ball(x,1.17,2.76,.21,.21,.57,accent);
      hands.push(ball(x,1.2,3.01,.18,.15,.25,skin));
    }
    actors.push({hands,led,accent,key:b.room.key});
  }
  let withBoards=false;
  function rebuild(layout,roleOf,inside) {
    for (const sign of signs) {
      scene.remove(sign);
      sign.material.map.dispose();
      sign.material.dispose();
    }
    signs.length = 0;
    for(const batch of batches.values()){scene.remove(batch.mesh);batch.mesh.dispose();}
    for(const board of boards){scene.remove(board.mesh);board.texture.dispose();board.mesh.material.dispose();}
    for(const m of hits)scene.remove(m);
    hits.length=0; chatWorld=null;
    batches.clear(); actors.length=0; boards.length=0;
    layout.forEach((b,i)=>room(b,b.index ?? i,roleOf(b.room).color,inside));
    if (inside) {
      // En la visita se cierra la maqueta y se prolonga la vista tras los ventanales.
      box(3,2.77,3,6,.12,6,'#eee8df',0,0,0,luminous);
      box(6.03,1.35,3,.12,2.7,6,'#e3dbcf',0,0,0,luminous);
      box(3,2.56,0,6,.22,.14,white);
      box(0,2.56,3,.14,.22,6,white);
      for (const x of [1.5,4.5]) box(x,2.68,3,.28,.04,4.8,'#fff5ce',0,0,0,luminous);
      box(3,1,-18,80,40,.1,'#cae6f4',0,0,0,luminous);
      for(let j=0;j<20;j++){
        const x=j*1.7-14, y=.55+(j*13%9)*.26;
        box(x,y-4,-9-j%3,1.65,8,1,'#a4bac8',0,0,0,luminous);
        for(let k=0;k<6;k++)box(x,y-.22-k*.48,-8.48-j%3,1.48,.21,.03,'#d7e8ee',0,0,0,luminous);
      }
    }
    for(const batch of batches.values()){
      const mesh=batch.mesh=new T.InstancedMesh(batch.geometry,batch.material,batch.items.length);
      mesh.castShadow=mesh.receiveShadow=batch.material===matte;
      batch.items.forEach(({obj,color},j)=>{
        mesh.setMatrixAt(j,obj.matrix);mesh.setColorAt(j,new T.Color(color));
        obj.userData={mesh,j};
      });
      scene.add(mesh);
    }
    const x=Math.max(...layout.map(b=>b.x1))/2,z=Math.max(...layout.map(b=>b.y1))/2;
    sun.target.position.set(x,0,z);sun.position.set(x+6,15,z-8);
    const r=Math.hypot(x,z)+3;
    Object.assign(sun.shadow.camera,{left:-r,right:r,top:r,bottom:-r,far:65});
    sun.shadow.camera.updateProjectionMatrix();
  }
  return {layer,renderer,get hits(){return hits;},get chatWorld(){return chatWorld;},render(state,canvas,angle,roleOf,t,reduced,paintBoard,inside){
    if(!state.layout.length)return;
    withBoards=Boolean(paintBoard);
    const layout=inside ? [{room:inside.room,index:inside.room.index ?? state.layout.findIndex(b=>b.room.key===inside.room.key),x0:0,y0:0,x1:6,y1:6}] : state.layout;
    const key=JSON.stringify([withBoards,!!inside,inside?.salesDoor,layout.map(b=>[b.room.key,b.room.role,b.room.name,b.room.stage,b.x0,b.y0])]);
    const changed=key!==signature;
    if(changed){rebuild(layout,roleOf,inside);signature=key;}
    const {scale,ox,oy}=state.view, unit=scale*32*Math.SQRT2;
    const size=Math.min(1,1900/canvas.width,1350/canvas.height);
    const w=Math.round(canvas.width*size),h=Math.round(canvas.height*size);
    const resized=w!==layer.width||h!==layer.height;
    if(resized)renderer.setSize(w,h,false);
    if(!changed&&!resized&&t-last<50)return;
    last=t;
    Object.assign(camera,{left:-ox/unit,right:(canvas.width-ox)/unit,top:oy/unit,bottom:(oy-canvas.height)/unit});
    camera.position.set(Math.sin(angle)*Math.sqrt(3),1,Math.cos(angle)*Math.sqrt(3)).multiplyScalar(36);
    camera.lookAt(0,0,0);camera.updateProjectionMatrix();
    for(const actor of actors){
      const busy=state.active[actor.key]?.until>t;
      actor.hands.forEach((hand,i)=>{
        const {mesh,j}=hand.userData;
        hand.position.y=1.2+(busy&&!reduced?.047*Math.sin(t*.023+i*3):0);
        hand.updateMatrix();mesh.setMatrixAt(j,hand.matrix);mesh.instanceMatrix.needsUpdate=true;
      });
      const {mesh,j}=actor.led.userData;
      mesh.setColorAt(j,new T.Color(busy?'#53ffd4':actor.accent));mesh.instanceColor.needsUpdate=true;
    }
    if(paintBoard) for(const board of boards){
      paintBoard(board.room,board.ctx,board.paper.width,board.paper.height,t);
      board.texture.needsUpdate=true;
    }
    renderer.render(scene,inside?.camera || camera);
  }};
}
