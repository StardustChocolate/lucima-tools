/* The two live cuts around the offline 3D sequence. All positions are in CSS pixels. */
(() => {
  'use strict';
  const timing = Object.freeze({...{intro:7.5,hold:6,fps:60},...window.LucimaTracks?.timing});
  const pi = Math.PI;
  const mix = (a, b, k) => a + (b - a) * k;
  const clamp = x => Math.max(0, Math.min(1, x));
  const ease = (a, b, x) => { const k = clamp((x - a) / (b - a)); return k * k * (3 - 2 * k); };
  const pulse = (time, at, width) => Math.exp(-(((time - at) / width) ** 2));
  const xy = (x, y) => ({ x, y });
  const point = (a, b, k) => xy(mix(a.x, b.x, k), mix(a.y, b.y, k));
  const middle = r => xy(r.x + r.width / 2, r.y + r.height / 2);
  const cubic = (a,b,c,d,k) => point(point(point(a,b,k),point(b,c,k),k),point(point(b,c,k),point(c,d,k),k),k);
  const type = (width, height) => {
    const ratio=width/height;
    return ratio>=1.18?'wide':ratio>=.65?'panel':'phone';
  };
  // Original artwork size, then maximum crop and left/top share per axis. On a
  // narrow desktop spare the wordmark at the left. On shorter phones
  // remove space below the hand first. Extend the matte past these limits.
  const safe = {
    wide:  [1920,1080,.206,.18,.092,.57],
    panel: [1440,1600,.158,.51,.065,.5],
    phone: [1080,2400,.037,.26,.252,.068]
  };

  function fit(format, width, height) {
    const [w,h,cropX,left,cropY,top]=safe[format];
    const scale=Math.min(Math.max(width/w,height/h),width/(w*(1-cropX)),height/(h*(1-cropY)));
    const dw=width-w*scale, dh=height-h*scale;
    const x=dw>0?dw:dw*left;
    const y=dh>0?dh:dh*top;
    return {format, width, height, w:w*scale, h:h*scale, x, y, scale};
  }

  function crystalAt(frame, time) {
    const track = window.LucimaTracks?.[frame.format]?.[2];
    const {intro,hold}=timing;
    const t = time < intro ? time : intro + (time - intro) % hold;
    if (!track) return {...xy(frame.width/2, frame.height/2),size:frame.scale*168};
    const rate = (track.length/3-1)/(intro+hold);
    const index = Math.max(0, Math.floor(t*rate));
    const weight = clamp(t*rate-index);
    const sample = i => mix(track[index*3+i],track[index*3+i+3],weight)*frame.scale;
    const x=frame.x+sample(0),y=frame.y+sample(1);
    const inset=Math.min(x,frame.width-x,y,frame.height-y);
    // Trimming an edge must not trim the optical return itself. The pivot
    // stays on the movie. Only the radius of the live effect is limited.
    return {x,y,size:Math.min(sample(2),Math.max(1,inset*1.09))};
  }

  function box(g, r, radius, fill, stroke, strokeWidth=1) {
    g.beginPath();
    if (g.roundRect) g.roundRect(r.x, r.y, r.width, r.height, Math.max(0,radius));
    else g.rect(r.x, r.y, r.width, r.height);
    if (fill) {g.fillStyle = fill;g.fill();}
    if (stroke) {g.strokeStyle = stroke;g.lineWidth = strokeWidth;g.stroke();}
  }
  const ray = new Path2D(window.LucimaTracks?.ray || 'M-340 -267L-267 -340L-80 -155L-155 -80Z');
  function rays(g,x,y,side,colour='#ff589e',twist=0,spread=0) {
    if (side < .05) return;
    g.save();
    g.translate(x,y);
    g.rotate(twist);
    g.scale(side/1000,side/1000);
    g.fillStyle=colour;
    for(let i=0;i<4;i++) {
      g.save();
      g.translate(-spread,-spread);
      g.fill(ray);
      g.restore();
      g.rotate(pi*.5);
    }
    g.restore();
  }
  function speck(g,x,y,r,fill) {
    g.fillStyle=fill;
    g.beginPath();g.arc(x,y,r,0,pi*2);g.fill();
  }
  function glow(g, x, y, r, color='244,108,245', strength=1) {
    if (r<.05 || strength<.003) return;
    const light=g.createRadialGradient(x,y,0,x,y,r);
    light.addColorStop(0,'rgba('+color+','+strength+')');
    light.addColorStop(.26,'rgba('+color+','+(strength*.57)+')');
    light.addColorStop(1,'rgba('+color+',0)');
    g.fillStyle=light;g.fillRect(x-r,y-r,r*2,r*2);
  }

  /**
   * Construct a non-sensitive stand-in for the card. The only host information used is
   * element geometry and theme colours. No form values, account names, or HTML are copied.
   */
  function plate(card) {
    const r=card?.getBoundingClientRect();
    if (!r?.width || !r.height) return null;
    const w=r.width, h=r.height;
    const source=document.createElement('canvas');
    const factor=Math.min(2, 1480/Math.max(w,h));
    source.width=Math.round(w*factor);source.height=Math.round(h*factor);
    const g=source.getContext('2d');
    g.scale(factor,factor);
    const theme=getComputedStyle(card);
    const token=(key,fallback)=>theme.getPropertyValue(key).trim()||fallback;
    const accent=token('--accent','#ff7fac');
    const accent2=token('--accent-2','#a06bff');
    const rect=element=>{
      const b=element.getBoundingClientRect();
      return {x:b.x-r.x,y:b.y-r.y,width:b.width,height:b.height};
    };
    const paint=(b)=>{
      const br=g.createLinearGradient(b.x,b.y,b.x+b.width,b.y+b.height);
      br.addColorStop(0,accent);br.addColorStop(1,accent2);
      return br;
    };
    const h1=card.querySelector('.login-brand h1');
    const logo=card.querySelector('.login-brand .logo');
    box(g,{x:1,y:1,width:w-2,height:h-2},parseFloat(theme.borderRadius)||20,
        token('--panel-solid','#0e1425'),token('--border-strong','#883564'));
    const emblem=logo ? rect(logo):{x:w/2-29,y:40,width:58,height:58};
    const center=middle(emblem);
    glow(g,center.x,center.y,emblem.width*.91,'231,77,139',.19);
    // Only the metal backing stays on the nine panels. The live vector rays
    // travel once, independently, without sampling the file:// image.
    const glint=g.createLinearGradient(emblem.x,emblem.y,emblem.x,emblem.y+emblem.height);
    glint.addColorStop(0,'#504457');glint.addColorStop(.46,'#2c192d');glint.addColorStop(1,'#27253c');
    box(g,emblem,emblem.width*.265,glint,'#72576b',.65);
    g.textBaseline='middle';
    g.textAlign='center';
    if(h1) {
      const hRect=rect(h1);
      const style=getComputedStyle(h1);
      g.font='800 '+style.fontSize+' '+theme.fontFamily;
      g.letterSpacing='1.5px';
      const a=g.measureText('Lucima').width,b=g.measureText('Tools').width;
      g.fillStyle=token('--text','#e2e5ff');
      g.fillText('Lucima',middle(hRect).x-(b+3)*.5,middle(hRect).y);
      g.fillStyle=accent;
      g.fillText('Tools',middle(hRect).x+(a+3)*.5,middle(hRect).y);
      g.letterSpacing='0px';
    }
    function placeholder(el){
      const b=rect(el);
      if(!b.width) return;
      const k=middle(b);
      const line=Math.min(b.width*.65,102);
      box(g,{x:k.x-line/2,y:k.y-2,width:line,height:4},2,'#aaafd06b');
    }
    for(const el of card.querySelectorAll('.login-brand .sub, .field label, .login-mode-link')){
      placeholder(el);
    }
    for(const el of card.querySelectorAll('.field input, .theme-mini, #loginBtn')){
      const b=rect(el);
      if(!b.width) continue;
      const primary=el.id==='loginBtn';
      const k=middle(b);
      box(g,b,Math.min(14,b.height*.25),primary?paint(b):'#a785e51b',primary?null:'#cf9fed60');
      if (primary) {
        g.font='700 14px '+theme.fontFamily;g.fillStyle='#fff';g.fillText('登录',k.x,k.y);
      }else rays(g,k.x,k.y,Math.min(b.width,b.height)*.72,'#e6cafa84');
    }
    // The real account picker scrolls independently. Clip partial rows and avoid
    // painting offscreen accounts over the heading or the login actions.
    const grid=card.querySelector('.saved-login-grid');
    if(grid?.clientHeight){
      const view=rect(grid);
      g.save();
      g.beginPath();
      g.rect(view.x,view.y,view.width,view.height);
      g.clip();
      for(const tile of grid.children){
        const bounds=rect(tile);
        if(bounds.y>=view.y+view.height)break;
        if(bounds.y+bounds.height<=view.y)continue;
        placeholder(tile.querySelector('.saved-login-name'));
        const b=rect(tile.querySelector('.saved-login-avatar'));
        const k=middle(b);
        box(g,b,Math.min(14,b.height*.25),'#a785e51b','#cf9fed60');
        const radius=Math.min(b.width,b.height);
        g.save();
        g.translate(k.x,k.y);
        g.rotate(-.18);
        glow(g,0,0,radius*.8,'241,113,237',.32);
        rays(g,0,0,radius*.84,'#ffa5d2');
        g.restore();
      }
      g.restore();
    }
    return {source, r, center, emblem, factor};
  }

  function refreshCanvas(canvas, w, h) {
    const ratio=Math.min(window.devicePixelRatio||1,2,2560/w,2560/h);
    const ww=Math.round(w*ratio),hh=Math.round(h*ratio);
    if (canvas.width!==ww || canvas.height!==hh) {canvas.width=ww;canvas.height=hh;}
    const g=canvas.getContext('2d');
    g.setTransform(canvas.width/w,0,0,canvas.height/h,0,0);
    g.clearRect(0,0,w,h);
    return g;
  }

  // The launcher has four independent rays. Let them travel in opposed
  // pairs and keep the centre clear as the image aperture closes.
  function lightArc(g, x, y, length, rotation, intensity, width) {
    if (length<1 || intensity<.002) return;
    g.save();
    g.globalAlpha*=intensity;
    g.translate(x,y);
    g.rotate(rotation);
    g.scale(length,length);
    const stroke=g.createLinearGradient(-1,0,1,0);
    stroke.addColorStop(0,'#8755fa00');
    stroke.addColorStop(.35,'#f982d168');
    stroke.addColorStop(.78,'#ffc5e6d6');
    stroke.addColorStop(1,'#fff1ff12');
    g.lineWidth=width/length;
    g.strokeStyle=stroke;
    g.beginPath();
    g.moveTo(-1,0);
    g.bezierCurveTo(-.46,-.43,.58,-.34,1,0);
    g.stroke();
    g.restore();
  }

  function fold(canvas, frame, movieTime, card) {
    const g=refreshCanvas(canvas,frame.width,frame.height);
    if(!card || movieTime>.688)return;
    const t=movieTime;
    const {source,r,center,emblem}=card;
    const F=crystalAt(frame,t);
    const boxCenter=middle(r);
    const fall=ease(.036,.471,t);
    const glint=pulse(t,.399,.113);
    const k=point(boxCenter,F,fall);
    const originalX=r.width/3,originalY=r.height/3;
    const final=F.size*.354;
    const seam=ease(.043,.176,t);
    const shadow=(1-ease(.316,.49,t));
    const alpha=ease(.001,.082,t)*(1-ease(.347,.485,t));
    const spin=-.184*Math.sin(pi*fall);
    const boost=1+.086*pulse(t,.107,.074);
    const petals=Math.sin(fall*pi);
    const unit=Math.min(frame.width,frame.height);
    g.save();
    g.globalCompositeOperation='lighter';
    for(let j=0;j<4;j++){
      const a=j*pi*.5+fall*1.57-.42, rate=clamp(t*2.25-.015*j);
      const r0=mix(unit*.633,unit*.083,rate), lift=Math.sin(pi*rate);
      const x=k.x+Math.cos(a)*r0,y=k.y+Math.sin(a)*r0;
      lightArc(g,k.x,k.y,r0,a,.49*lift,1.17);
      glow(g,x,y,unit*.086,'244,75,191',.12*lift);
    }
    g.restore();
    if (alpha>.001) {
      g.save();
      g.translate(k.x,k.y);
      g.rotate(spin);
      g.globalAlpha=alpha;
      glow(g,0,0,r.width*.86,'165,65,255',.34);
      const order=[0,2,8,6,1,5,7,3,4];
      for (const tile of order) {
        const column=tile%3, row=Math.floor(tile/3), i=column-1,j=row-1;
        const wait=(Math.abs(i)+Math.abs(j))*.023;
        const close=ease(.121-wait,.466-wait,t);
        const bend=close*(1-close)*4;
        const sizeX=mix(originalX*boost,final,close);
        const sizeY=mix(originalY*boost,final,close);
        const sheetX=(i*sizeX)*(1+.386*petals);
        const sheetY=(j*sizeY)*(1+.273*petals);
        const cardRect={x:-sizeX/2,y:-sizeY/2,width:sizeX+.38,height:sizeY+.38};
        g.save();
        g.translate(sheetX,sheetY);
        g.rotate((j*.192-i*.143)*petals);
        g.transform(1-.47*Math.abs(i)*bend,-.186*i*bend,.148*j*bend,1-.34*Math.abs(j)*bend,0,0);
        g.drawImage(source,column*source.width/3,row*source.height/3,source.width/3,source.height/3,
                    cardRect.x,cardRect.y,cardRect.width,cardRect.height);
        const surface=paintFold(g,cardRect,t*4+i*.18+j*.24,seam,glint);
        const steel=ease(.187,.389,t);
        box(g,cardRect,seam*(5.4-4.2*steel),surface,'rgba(253,194,255,'+seam*(1-steel)+')',.84+close);
        if(steel>0) {
          const tone=22+j*6+i*3;
          box(g,cardRect,2,'rgba('+tone+','+(tone-5)+','+(tone+11)+','+steel+')',
              'rgba(11,10,22,'+steel+')',1.05);
        }
        g.restore();
      }
      g.restore();
    }
    // The four rays travel from the live logo to the centre tile, preserving their gap.
    const start=xy(center.x+r.x,center.y+r.y);
    const travel=ease(.051,.422,t);
    const dest=point(start,F,travel);
    const size=mix(emblem.width,F.size*.407,travel)*(1+.42*petals);
    g.save();
    g.globalCompositeOperation='lighter';
    g.globalAlpha=ease(.001,.049,t)*(1-ease(.388,.482,t));
    glow(g,dest.x,dest.y,size*(.72+.21*glint),'250,42,140',.32);
    g.globalCompositeOperation='source-over';
    rays(g,dest.x,dest.y,size,'#ff75b4',.5*pi*travel,116*petals);
    g.restore();
    if(t<.53){
      g.save();
      g.globalCompositeOperation='lighter';
      g.globalAlpha=glint*shadow;
      glow(g,F.x,F.y,Math.max(41,frame.scale*236),'241,98,206',.29);
      g.restore();
    }
  }

  function paintFold(g,b,t,seam,shine) {
    const paint=g.createLinearGradient(b.x,b.y,b.x+b.width,b.y+b.height);
    const light=.28+.22*Math.sin(t*3.34);
    paint.addColorStop(0,'rgba(168,124,255,'+seam*light+')');
    paint.addColorStop(.56,'rgba(245,73,172,'+seam*(.09+.37*shine)+')');
    paint.addColorStop(1,'rgba(212,232,255,'+seam*(.29+.52*shine)+')');
    return paint;
  }

  function releaseAt(scene, t, from, to) {
    const light=pulse(t,.191,.108);
    const shrink=ease(.021,.502,t);
    const reach=Math.hypot(Math.max(from.x,scene.width-from.x),Math.max(from.y,scene.height-from.y))*1.035;
    const radius=mix(reach+3,Math.max(12,from.size*.17),shrink);
    const travel=ease(.341,.718,t);
    const span=Math.hypot(from.x-to.x,from.y-to.y);
    const hand=xy(Math.min(scene.width*.921,from.x+span*.29),Math.max(from.size*.18,from.y-span*.23));
    const home=xy(to.x+span*.34,Math.max(to.y+3,from.y*.51));
    const tip=cubic(from,hand,home,to,travel);
    const strobe=1+.11*light;
    return {light,radius,travel,tip,strobe,hand,home};
  }

  function aperture(origin,radius,t){
    // Project a rotating, bevelled square. Clip and stroke share the exact
    // same vertices at every possible frame rate and window size.
    const q=ease(.005,.514,t);
    const angle=-.31*q-.48*Math.sin(pi*q);
    const co=Math.cos(angle),si=Math.sin(angle);
    const corners=[];
    const cut=.89-.28*Math.sin(pi*q);
    for(let i=0;i<4;i++){
      const a=i*pi*.5;
      const axis=xy(Math.cos(a),Math.sin(a));
      const v=xy(-axis.y,axis.x);
      for(const side of [-1,1]){
        const dx=(axis.x+v.x*cut*side)*radius;
        const dy=(axis.y+v.y*cut*side)*radius;
        corners.push(xy(origin.x+dx*co-dy*si,origin.y+dx*si+dy*co));
      }
    }
    return corners;
  }

  function release(canvas, frame, t, from, to, image, failure=false) {
    const g=refreshCanvas(canvas,frame.width,frame.height);
    if(failure) {
      const fade=1-ease(0,.281,t);
      image.style.opacity=fade;
      image.style.transform='scale('+(1+.042*(1-fade))+')';
      return;
    }
    const {light,radius,travel,tip,strobe,hand,home}=releaseAt(frame,t,from,to);
    const {x,y}=from;
    const vertices=aperture(from,radius,t);
    image.style.clipPath='polygon('+vertices.map(v=>v.x+'px '+v.y+'px').join(',')+')';
    image.style.opacity=1-ease(.387,.515,t);
    const picture=image.querySelector('.lci-frame,.frozen');
    if(picture) {
      picture.style.transformOrigin=(from.x-(picture.offsetLeft||0))+'px '+(from.y-(picture.offsetTop||0))+'px';
      picture.style.transform='scale('+(1+.042*ease(0,.401,t))+')';
    }
    const intensity=ease(0,.116,t)*(1-ease(.616,.89,t));
    const size=mix(Math.max(36,from.size*.486),to.size,travel);
    g.save();
    g.globalCompositeOperation='lighter';
    g.globalAlpha=intensity;
    if(t<.56) {
      const rr=radius;
      const a=from.x,b=from.y;
      const c=ease(.043,.16,t)*(1-ease(.392,.531,t));
      for (const [extra,width,alpha] of [[0,21,.064],[0,7,.132],[0,1.38,.721],[11,.85,.253]]) {
        const corners=extra?aperture(from,rr+extra,t):vertices;
        g.beginPath();
        corners.forEach((pt,i)=>i?g.lineTo(pt.x,pt.y):g.moveTo(pt.x,pt.y));
        g.closePath();
        g.lineJoin='round';g.lineWidth=width;
        g.strokeStyle='rgba(255,146,210,'+(alpha*c)+')';
        g.stroke();
      }
      for(let i=0;i<4;i++){
        const v=vertices[i*2+1],next=vertices[(i*2+2)%8];
        const pt=point(v,next,.5), turn=Math.atan2(pt.y-b,pt.x-a);
        const len=Math.hypot(pt.x-a,pt.y-b)*.5;
        lightArc(g,(pt.x+a)*.5,(pt.y+b)*.5,len,turn,c*.53,1.25);
        glow(g,pt.x,pt.y,36,'255,181,205',c*.592);
      }
      glow(g,a,b,from.size*1.27,'201,79,255',.38*light);
      glow(g,a,b,from.size*.69,'255,158,219',.42*light);
      for(let j=0;j<38;j++){
        const speed=1+.41*Math.sin(j*19.19);
        const step=ease(.007,.383,t*speed);
        const theta=j*2.39996+.81*step;
        const span=from.size*(1.33+.91*Math.cos(j*27.8))*(1-step);
        const d=1.2+.81*Math.sin(j*3.159);
        const xx=a+span*Math.cos(theta), yy=b+span*Math.sin(theta);
        g.globalAlpha=intensity*Math.sin(pi*step);
        glow(g,xx,yy,d*5.3,'224,86,247',.47);
        speck(g,xx,yy,d,'#ffe0ff');
      }
      g.globalAlpha=intensity;
    }
    for(let j=0;j<(travel>0?31:1);j++){
      const v=j/30;
      const trail=Math.max(0,travel-.375*v*(1-ease(.64,.87,t)));
      const spot=cubic(from,hand,home,to,trail);
      g.globalAlpha=intensity*(1-v)**1.56;
      glow(g,spot.x,spot.y,(.67-v*.41)*size*1.49,'244,70,175',.105);
      if (travel>0) rays(g,spot.x,spot.y,(1-v)*size*.71,'#ff518733',trail*pi*.5);
    }
    g.globalAlpha=intensity;
    glow(g,tip.x,tip.y,Math.max(17,size*1.1),'255,99,168',.34);
    g.globalCompositeOperation='source-over';
    g.globalAlpha=intensity*ease(.168,.372,t);
    rays(g,tip.x,tip.y,size*strobe,'#ff8fbb',travel*pi*.5,190*(1-ease(.19,.446,t)));
    g.restore();
    const spark=pulse(t,.686,.057);
    glow(g,to.x,to.y,42,'255,137,191',spark*.35);
  }

  function locateTarget(el) {
    for(const item of [el,document.querySelector('.side-brand .logo'),document.getElementById('menuBtn')]){
      const b=item?.getBoundingClientRect();
      if(b && b.width && b.height && b.x>=0 && b.right<=innerWidth+1) return {...middle(b),size:b.width};
    }
    return {x:Math.min(innerWidth*.12,52),y:48,size:42};
  }
  window.LucimaMotion=Object.freeze({type,fit,crystalAt,plate,fold,release,locateTarget,ease,timing});
})();
