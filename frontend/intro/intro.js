/* LucimaTools intro · Login UI only. No account data or network operations. */
(() => {
  'use strict';
  const Motion = window.LucimaMotion;
  const {intro:duration,hold:period}=Motion?.timing||{intro:7.5,hold:6};
  const script=new URL(document.currentScript.src);
  const base=new URL('./media/',script);
  // 视频和同构图静帧跟随播放器缓存版本，避免旧片段套用新轨迹。
  const src=name=>new URL(name+script.search,base).href;
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  const choose = () => Motion.type(innerWidth,innerHeight);
  let active=null, prepared=null;
  const node=(name,cls,parent)=>{
    const it=document.createElement(name);
    if(cls) it.className=cls;
    if(parent)parent.append(it);
    return it;
  };
  function clip(name) {
    const v=node('video');
    v.muted=true;v.defaultMuted=true;v.playsInline=true;
    v.preload='auto';v.disablePictureInPicture=true;v.disableRemotePlayback=true;
    v.setAttribute('aria-hidden','true');v.tabIndex=-1;
    v.src=src(name+'.mp4');
    return v;
  }
  function dispose(v) {
    if(!v)return;
    v.pause();
    v.removeAttribute('src');
    v.load();
    v.remove();
  }
  function prepare() {
    if(active || reduce.matches || !Motion || document.hidden || navigator.connection?.saveData)return;
    const name=choose();
    if(prepared?.name===name)return;
    if(prepared) dispose(prepared.v);
    prepared={name,v:clip(name+'-intro')};
    prepared.v.load();
  }
  const play = (element,fail) => {
    // Pausing a pending play() when the WebView is hidden is not a decode failure.
    try {element.play()?.catch(error=>{if(error.name!=='AbortError')fail?.();});}
    catch {fail?.();}
  };
  function begin(options={}) {
    if(active)return active;
    if(!Motion || !document.body || reduce.matches || options.disabled) {
      const noop=()=>{};
      return {ready:noop,fail:noop,skip:noop,cancel:noop,finished:Promise.resolve('omitted')};
    }
    let format=choose();
    const onEnd = reason => options.onEnd?.(reason);
    const originalFocus=document.activeElement;
    const card=options.card||document.querySelector('#loginPanel');
    const replica=Motion.plate(card);
    let layout=Motion.fit(format,innerWidth,innerHeight);
    let resolve;
    const finished=new Promise(r=>{resolve=r;});
    const root=node('div','lci-root');
    root.setAttribute('role','dialog');
    root.setAttribute('aria-modal','true');
    root.setAttribute('aria-label','正在进入 LucimaTools');
    root.tabIndex=-1;
    const shroud=node('div','lci-shroud',root);
    const scene=node('div','lci-scene',root);
    const matte=node('div','lci-matte',scene);
    // When a safety crop leaves room above or beside the painting, carry its
    // edge light into the matte. Never create a second video or read a pixel.
    let halo=null, side=null, lastSample=-1;
    function fitLight(where,x,y,w,h,reach){
      side=where;
      if(!side){halo?.remove();halo=null;return;}
      if(!halo){
        halo=node('canvas','',matte);
        halo.setAttribute('aria-hidden','true');
      }
      const left=side==='left';
      halo.width=left?3:56;
      halo.height=left?12:3;
      lastSample=-1;
      const band=left?w*reach*.01:h*reach*.01;
      // On short phones the left edge runs alongside the cube and hand.
      // Spread the light into the whole gutter so it doesn't form a bright line.
      const bleed=Math.min(left?x:y,band*(left && format!=='phone'?1.16:4.25));
      const extent=(left?x:y)+band;
      const direction=left?'right':'bottom';
      const mask='linear-gradient(to '+direction+',transparent '+(extent-band-bleed)+'px,#000 '+(extent-band*.89)+'px,transparent 100%)';
      Object.assign(halo.style,{position:'absolute',left:left?'0':x+'px',top:left?y+'px':'0',
        width:(left?extent:w)+'px',height:(left?h:extent)+'px',maskImage:mask,webkitMaskImage:mask,
        opacity:!left?'1':format==='phone'?'.62':'.79'});
    }
    function edgeLight(){
      if(!halo || !visible || state!=='playing')return;
      const sw=visible.videoWidth||visible.naturalWidth,sh=visible.videoHeight||visible.naturalHeight;
      if(!sw || !sh || visible.readyState<2)return;
      const time=visible.currentTime??0;
      if(Math.abs(time-lastSample)<.04)return;
      lastSample=time;
      const g=halo.getContext('2d');
      if(!g)return;
      g.imageSmoothingQuality='medium';
      // The sampled zone stays clear of the corner of the wordmark and cube.
      const left=side==='left';
      g.drawImage(visible,0,0,left?sw*.024:sw,left?sh:sh*.015,0,0,halo.width,halo.height);
      if(left && format==='wide'){
        // The streak of hair dies into a broad light, clear of the logo.
        g.globalAlpha=.72;
        g.drawImage(visible,0,sh*.43,sw*.025,sh*.11,0,8,3,4);
        g.globalAlpha=1;
      }
    }
    const frame=node('div','lci-frame',scene);
    const still=node('img','lci-static',frame);
    still.alt='';
    const spinner=node('div','lci-spinner',scene);
    spinner.hidden=true;
    const fx=node('canvas','lci-fx',root);
    fx.setAttribute('aria-hidden','true');
    const hint=node('div','lci-readout',root);
    hint.setAttribute('role','status');
    const skipBtn=node('button','lci-skip',root);
    skipBtn.type='button';
    skipBtn.title='跳过动画（Esc）';
    skipBtn.setAttribute('aria-label',skipBtn.title);
    skipBtn.innerHTML='<svg viewBox="0 0 24 24"><path d="m4 6 8 6-8 6M11 6l8 6-8 6M21 6v12"/></svg>';
    let movie=prepared?.name===format?prepared.v:clip(format+'-intro');
    if(prepared && prepared.v!==movie)dispose(prepared.v);
    prepared=null;
    frame.append(movie);
    let hold=null, visible=null;
    let pending=null, previous=null, resizeTimer, fadeTimer, syncFrame, resizeDeadline;
    let state='playing', skipped=false, failedMedia=false, movieStarted=false;
    let currentTime=0, releaseTime=0, endFrom, endTo, raf, timer, controlTimer;
    let lastVideoTime=0, lastAdvance=performance.now(), startedAt=lastAdvance, pausedAt=null;
    let closed=false, sentHold=false, controlPoint=null, retryAt=0;
    let endReason=null;
    const events=new AbortController();
    const listen=(el,type,fn,capture=false)=>el.addEventListener(type,fn,{capture,signal:events.signal});
    const locked=[...new Set([options.loginView||document.getElementById('loginView'),
                              options.appView||document.getElementById('appView')])].filter(el=>el&&!el.inert);
    const ticket={
      finished,
      ready(){settle('ready');},
      fail(){settle('failed');},
      skip() {
        if(closed||state==='out'||skipped)return;
        skipped=true;
        stopReframe();
        if(endReason){leave();return;}
        // Never expose the main application before it has actually signalled readiness.
        state='waiting';root.dataset.phase='waiting';
        movie.pause();hold?.pause();
        frame.style.opacity=0;scene.style.opacity=1;
        halo?.remove();halo=null;
        shroud.style.opacity=0;
        fx.style.opacity=0;
        spinner.hidden=false;
        hint.textContent=options.waitingText||'正在登录…';
        skipBtn.hidden=true;
        root.focus({preventScroll:true});
      },
      cancel(){finish('cancelled');}
    };

    // Fast responses wait for the last frame of the opening, including failures.
    // Once the title is looping, the first result can cut straight to the exit.
    function settle(reason){
      if(closed || endReason)return;
      endReason=reason;
      clearTimeout(timer);
      if(skipped || failedMedia || sentHold || movie.ended)leave();
    }

    function resize(){
      layout=Motion.fit(format,innerWidth,innerHeight);
      const {x,y,w,h}=layout;
      frame.dataset.layout=format;
      const fadeLeft=x>2;
      const fadeTop=y>2;
      const fadeEnd={wide:8,panel:4.8,phone:3.6}[format];
      let mask=fadeTop?'linear-gradient(to bottom,transparent 0%,black '+fadeEnd+'%)':
        fadeLeft?'linear-gradient(to right,transparent 0%,black '+(format==='wide'?8:4)+'%)':'none';
      // The hair reaches the left edge of both landscape and tablet artwork.
      // Feather the ends without covering the hand or the wordmark.
      if(fadeLeft && format!=='phone'){
        const falloff=format==='wide'?'20% 46%':'14% 34%';
        mask+=',radial-gradient(ellipse '+falloff+' at 0% 100%,transparent 1%,#0005 43%,black 100%)';
      }
      fitLight(fadeTop?'top':fadeLeft?'left':null,x,y,w,h,fadeTop?fadeEnd:format==='wide'?8:4);
      Object.assign(frame.style,{left:x+'px',top:y+'px',width:w+'px',height:h+'px',maskImage:mask,webkitMaskImage:mask,maskComposite:'intersect'});
      if(state==='out') {
        endFrom=Motion.crystalAt(layout,currentTime);
        endTo=Motion.locateTarget(options.target);
      }
    }
    // Resize the running shot immediately. After the resize settles, seek the
    // matching composition offscreen and dissolve only once its first frame exists.
    function clearPrevious(){
      clearTimeout(fadeTimer);
      if(!previous)return;
      dispose(previous.querySelector('video'));
      previous.remove();
      previous=null;
    }
    function stopReframe(){
      clearTimeout(resizeTimer);
      cancelAnimationFrame(syncFrame);
      clearTimeout(resizeDeadline);
      if(pending){
        const abandoned=pending;
        pending=null;
        abandoned.onloadedmetadata=abandoned.onerror=abandoned.onseeked=null;
        if(abandoned.tagName==='VIDEO')dispose(abandoned);
      }
      clearPrevious();
    }
    function scheduleLayout(){
      stopReframe();
      if(!closed && !document.hidden && state==='playing' && format!==choose()){
        resizeTimer=setTimeout(reframe,192);
      }
    }
    function reframe(){
      const target=choose();
      if(closed || state!=='playing' || document.hidden || format===target)return;
      if(failedMedia){
        const picture=pending=new Image();
        picture.src=src(target+'.webp');
        picture.decode().then(()=>{
          if(pending!==picture)return;
          pending=null;format=target;
          still.src=picture.src;
          resize();
        }).catch(()=>{if(pending===picture)pending=null;});
        return;
      }
      // Keep the original projection through the fold and through the handoff to the loop.
      if(!sentHold && (currentTime<.7 || currentTime>duration-.62)){
        scheduleLayout();return;
      }
      const looping=sentHold;
      const old=looping?hold:movie;
      if(!old || visible!==old){scheduleLayout();return;}
      const next=pending=clip(target+(looping?'-hold':'-intro'));
      // The visible movie is independent of this opportunistic switch.
      resizeDeadline=setTimeout(()=>{if(pending===next)stopReframe();},3600);
      next.loop=looping;
      next.onerror=()=>{if(pending===next)stopReframe();};
      next.onloadedmetadata=()=>{
        if(pending!==next)return;
        // Seek a little ahead of the old decoder. A muted decoder can catch
        // up offscreen without seeking the currently displayed film.
        const seek=old.currentTime+.162;
        next.currentTime=looping?seek%period:Math.min(duration-.16,seek);
      };
      next.onseeked=()=>{
        if(pending!==next)return;
        next.onseeked=null;
        if(old!==visible || looping!==sentHold){scheduleLayout();return;}
        const started=performance.now();
        const commit=()=>{
          if(pending!==next)return;
          if(old!==visible || looping!==sentHold || choose()!==target || (!looping && old.currentTime>duration-.29)){
            scheduleLayout();return;
          }
          let lag=old.currentTime-next.currentTime;
          if(looping)lag-=period*Math.round(lag/period);
          if(next.seeking || next.readyState<2 || (Math.abs(lag)>.065 && performance.now()-started<650)){
            if(!next.seeking && next.readyState>=2){
              const speed=lag>0 ? 1.36 : .32;
              if(next.playbackRate!==speed)next.playbackRate=speed;
            }
            syncFrame=requestAnimationFrame(commit);
            return;
          }
          next.playbackRate=1;
          clearTimeout(resizeDeadline);
          pending=null;
          next.onerror=next.onloadedmetadata=null;
          previous=frame.cloneNode(false);
          previous.className='lci-frame lci-previous';
          old.pause();
          previous.append(old);
          frame.after(previous);
          fadeTimer=setTimeout(clearPrevious,235);
          format=target;
          if(looping){
            hold=next;
            watchHold(next);
          }else{
            const obsolete=hold;
            hold=null;
            dispose(obsolete);
            movie=next;
            watchMovie(next);
          }
          visible=null;
          frame.append(next);
          resize();setLive(next);
          currentTime=lastVideoTime=(looping?duration:0)+next.currentTime;
          lastAdvance=performance.now();
        };
        next.play().then(()=>{if(pending===next)syncFrame=requestAnimationFrame(commit);})
          .catch(()=>{if(pending===next)stopReframe();});
      };
      next.load();
    }
    function watchMovie(v){
      listen(v,'ended',()=>{if(movie===v)completeIntro();});
      listen(v,'error',()=>{if(movie===v && !sentHold)poster();});
      listen(v,'playing',()=>{
        if(movie!==v)return;
        movieStarted=true;
        if(!sentHold && !failedMedia)setLive(v);
      });
    }
    function watchHold(v){
      listen(v,'error',()=>{if(hold===v && sentHold)poster();});
    }
    function setLive(v){
      if(visible===v || closed || state!=='playing')return;
      v.classList.add('lci-live');
      visible?.classList.remove('lci-live');
      visible=v;
      lastSample=-1;
      spinner.hidden=true;
    }
    function poster(){
      if(failedMedia || state!=='playing' || closed)return;
      failedMedia=true;
      stopReframe();
      movie.pause();hold?.pause();
      if(endReason){leave();return;}
      still.onload=()=>setLive(still);
      still.onerror=()=>{if(!closed)spinner.hidden=false;};
      still.src=src(format+'.webp');
      if(!visible)spinner.hidden=false;
      root.dataset.phase='poster';
      scheduleLayout();
    }
    function primeHold(){
      if(hold || endReason || failedMedia || closed || state!=='playing')return;
      hold=clip(format+'-hold');
      hold.loop=true;
      frame.append(hold);
      watchHold(hold);
      hold.load();
    }
    function completeIntro(){
      if(closed || state!=='playing' || sentHold || failedMedia)return;
      currentTime=duration;
      if(endReason){leave();return;}
      primeHold();
      sentHold=true;
      if(hold.error){poster();return;}
      const show=()=>{
        if(closed || state!=='playing' || failedMedia)return;
        setLive(hold);
        root.dataset.phase='hold';
        lastAdvance=performance.now();retryAt=0;
      };
      if(hold.requestVideoFrameCallback)hold.requestVideoFrameCallback(show);
      else listen(hold,'playing',show);
      play(hold,poster);
    }
    function beat(now){
      if(closed)return;
      if(state==='playing'){
        if(!movieStarted && movie.readyState>=2 && (movie.currentTime>0 || !movie.paused)){
          movieStarted=true;setLive(movie);
        }
        const clock=sentHold?duration+(hold?.currentTime||0):movie.currentTime;
        if(!failedMedia && clock!==lastVideoTime){
          lastVideoTime=clock;lastAdvance=now;retryAt=0;
        }
        if(!failedMedia && !document.hidden && !pending && now-lastAdvance>900){
          const live=sentHold?hold:movie;
          // Re-prime a stalled decoder once without replacing the composition.
          // This also recovers a paused WebView when its surface is restored.
          if(!retryAt && live?.readyState>=1 && !live.error){
            retryAt=now;
            if(live.paused)play(live,poster);
            else if(!live.seeking && !live.ended){
              try {live.currentTime=live.currentTime;} catch {}
            }
          }
          if(now-lastAdvance>3200 || live?.error)poster();
        }
        currentTime=failedMedia?Math.max(.69,clock):clock;
        if(halo){
          // Some WebViews cannot draw a hardware video frame to a canvas.
          // Only the optional edge light should disappear in that case.
          try {edgeLight();} catch {halo.remove();halo=null;}
        }
        if(!failedMedia && !pending && !sentHold && currentTime>=duration-1.78)primeHold();
        if(currentTime<=.69){
          Motion.fold(fx,layout,currentTime,replica);
          scene.style.opacity=Motion.ease(.039,.225,currentTime);
          shroud.style.opacity=Motion.ease(.018,.112,currentTime)*(1-Motion.ease(.184,.339,currentTime));
        }else{
          scene.style.opacity=1;shroud.style.opacity=0;fx.style.opacity=0;
        }
        if(!movieStarted && !failedMedia && now-startedAt>240){
          scene.style.opacity=Motion.ease(240,520,now-startedAt)*.76;
          spinner.hidden=false;
        }
        if(!endReason && now-startedAt>17500 && !hint.textContent)hint.textContent=options.waitingText||'正在登录…';
        if(!sentHold && (movie.ended||currentTime>=duration-.005))completeIntro();
      }else if(state==='out'){
        const t=(now-releaseTime)*.001;
        const back=endReason==='failed';
        if(skipped || failedMedia || currentTime<.42) {
          root.style.opacity=1-Motion.ease(0,.218,t);
          if(t>=.218){finish(endReason);return;}
        }else{
          Motion.release(fx,layout,t,endFrom,endTo,scene,back);
          if(t>=(back ? .286 : .89)){finish(endReason);return;}
        }
      }
      raf=requestAnimationFrame(beat);
    }
    function leave(){
      if(closed || state==='out')return;
      const back=endReason==='failed';
      if(document.hidden || reduce.matches){finish(endReason);return;}
      state='out';root.dataset.phase=back?'return':'release';
      stopReframe();
      hint.textContent='';
      skipBtn.hidden=true;
      movie.pause();hold?.pause();
      // Host readiness can arrive between animation ticks, including during
      // the move to the loop. Anchor the return to the decoder we just froze.
      if(!skipped && !failedMedia && visible?.tagName==='VIDEO'){
        currentTime=(visible===hold?duration:0)+visible.currentTime;
      }
      if(!skipped && !failedMedia && currentTime>=.42)fx.style.opacity=1;
      endFrom=Motion.crystalAt(layout,currentTime);
      endTo=Motion.locateTarget(options.target);
      releaseTime=performance.now();
    }
    function finish(reason){
      if(closed)return;
      closed=true;active=null;
      events.abort();
      stopReframe();
      clearTimeout(timer);clearTimeout(controlTimer);cancelAnimationFrame(raf);
      dispose(movie);dispose(hold);
      still.onload=null;still.onerror=null;
      root.remove();
      for(const el of locked)el.inert=false;
      const restore=reason==='ready'?options.focusTarget:originalFocus;
      if(restore?.isConnected && restore.getClientRects().length)restore.focus({preventScroll:true});
      resolve(reason);
      onEnd(reason);
    }
    function showControl(e) {
      if(e.pointerType==='mouse' && !controlPoint){
        controlPoint=xyEvent(e);return;
      }
      if(controlPoint && e.pointerType==='mouse' && Math.hypot(e.clientX-controlPoint.x,e.clientY-controlPoint.y)<8)return;
      controlPoint=xyEvent(e);
      root.dataset.control='';
      clearTimeout(controlTimer);
      controlTimer=setTimeout(()=>delete root.dataset.control,1640);
    }
    const xyEvent=e=>({x:e.clientX,y:e.clientY});
    function visibility(){
      if(document.hidden){
        stopReframe();
        pausedAt=performance.now();
        movie.pause();hold?.pause();
        if(state==='out')finish(endReason);
      }else if(state==='playing'){
        if(pausedAt!==null)startedAt+=performance.now()-pausedAt;
        pausedAt=null;lastAdvance=performance.now();
        scheduleLayout();
        if(!failedMedia)play(sentHold?hold:movie,poster);
      }
    }
    active=ticket;
    root.dataset.phase='intro';
    resize();
    document.body.append(root);
    locked.forEach(el=>{el.inert=true;});
    root.focus({preventScroll:true});
    listen(root,'pointermove',showControl);
    listen(root,'pointerdown',showControl);
    listen(skipBtn,'click',ticket.skip);
    watchMovie(movie);
    listen(document,'keydown',event=>{
      if(event.key==='Tab') {
        event.preventDefault();event.stopImmediatePropagation();
        (skipBtn.hidden?root:skipBtn).focus({preventScroll:true});
      }else if(event.key==='Escape'||event.key===' '||event.key==='Enter'){
        event.stopImmediatePropagation();event.preventDefault();
        if(!event.repeat)ticket.skip();
      }
    },true);
    listen(document,'visibilitychange',visibility);
    listen(window,'resize',()=>{resize();scheduleLayout();});
    listen(window,'pagehide',ticket.cancel);
    listen(reduce,'change',()=>{if(reduce.matches)finish('omitted');});
    // A slow login can outlast the watchdog. Only release a forgotten overlay.
    function checkPending(){
      if(closed || endReason)return;
      if(!options.pending?.() || skipped)finish('timeout');
      else timer=setTimeout(checkPending,60000);
    }
    timer=setTimeout(checkPending,60000);
    if(movie.error)poster();
    else play(movie,poster);
    raf=requestAnimationFrame(beat);
    return ticket;
  }
  function clear(){
    active?.cancel();
    if(prepared){dispose(prepared.v);prepared=null;}
  }
  window.LucimaIntro=Object.freeze({prepare,begin,clear});
})();
