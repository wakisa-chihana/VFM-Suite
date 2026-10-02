(function(){
  function ready(fn){document.readyState==='loading'?document.addEventListener('DOMContentLoaded',fn):fn();}
  function initLayoutSwitcher(){
    var switcher=document.querySelector('[data-layout-switcher]');
    if(!switcher) return;
    var app=document.getElementById('app');
    var currentLayout=(app&&app.dataset.layout)||'sidebar';
    var currentFluid=(app&&app.dataset.fluid)==='true';
    var activeKey=(app&&app.dataset.layoutChoice)||(currentLayout==='top'&&currentFluid?'top-fluid':currentLayout);
    try{
      var savedPos=JSON.parse(localStorage.getItem('vfm_layout_switcher_position')||'null');
      if(savedPos&&Number.isFinite(savedPos.left)&&Number.isFinite(savedPos.top)){
        switcher.style.left=savedPos.left+'px';
        switcher.style.top=savedPos.top+'px';
        switcher.style.right='auto';
        switcher.style.bottom='auto';
        switcher.style.transform='none';
      }
    }catch(e){}
    var drag={active:false,moved:false,startX:0,startY:0,left:0,top:0};
    switcher.addEventListener('contextmenu',function(e){
      e.preventDefault();
    });
    switcher.addEventListener('pointerdown',function(e){
      if(e.button!==undefined&&e.button!==2)return;
      e.preventDefault();
      drag.active=true;drag.moved=false;drag.startX=e.clientX;drag.startY=e.clientY;
      var rect=switcher.getBoundingClientRect();drag.left=rect.left;drag.top=rect.top;
      switcher.setPointerCapture&&switcher.setPointerCapture(e.pointerId);
    });
    switcher.addEventListener('pointermove',function(e){
      if(!drag.active)return;
      var dx=e.clientX-drag.startX,dy=e.clientY-drag.startY;
      if(Math.abs(dx)>5||Math.abs(dy)>5){
        drag.moved=true;
        switcher.classList.add('is-dragging');
      }
      if(!drag.moved)return;
      var rect=switcher.getBoundingClientRect();
      var nextLeft=Math.min(Math.max(8,drag.left+dx),window.innerWidth-rect.width-8);
      var nextTop=Math.min(Math.max(8,drag.top+dy),window.innerHeight-rect.height-8);
      switcher.style.left=nextLeft+'px';switcher.style.top=nextTop+'px';switcher.style.right='auto';switcher.style.bottom='auto';switcher.style.transform='none';
      e.preventDefault();
    });
    function endDrag(e){
      if(!drag.active)return;
      drag.active=false;switcher.classList.remove('is-dragging');
      if(drag.moved){
        var rect=switcher.getBoundingClientRect();
        try{localStorage.setItem('vfm_layout_switcher_position',JSON.stringify({left:Math.round(rect.left),top:Math.round(rect.top)}));}catch(err){}
      }
      setTimeout(function(){drag.moved=false;},0);
    }
    switcher.addEventListener('pointerup',endDrag);
    switcher.addEventListener('pointercancel',endDrag);
    function getCsrfToken(){
      var meta=document.querySelector('meta[name="csrf-token"]');
      if(meta&&meta.content)return meta.content;
      var match=document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
      return match?decodeURIComponent(match[1]):'';
    }
    function cleanLayoutUrl(){
      var url=new URL(window.location.href);
      url.searchParams.delete('layout');
      url.searchParams.delete('fluid');
      return url.toString();
    }
    function applyLayoutChoice(choice){
      if(!choice) return;
      try{localStorage.setItem('vfm_layout_choice',choice);}catch(e){}
      fetch('/vfmBatchProcessing/api/layout-preference/',{
        method:'POST',
        headers:{'Content-Type':'application/json','X-CSRFToken':getCsrfToken()},
        credentials:'same-origin',
        body:JSON.stringify({choice:choice})
      }).catch(function(){
        var url=new URL(window.location.href);
        if(choice==='sidebar'){url.searchParams.set('layout','sidebar');url.searchParams.delete('fluid');}
        if(choice==='top'||choice==='top-fluid'){url.searchParams.set('layout','top');url.searchParams.set('fluid','1');}
        window.location.assign(url.toString());
      }).then(function(response){
        if(!response)return;
        if(!response.ok)throw new Error('Could not save layout preference');
        window.location.assign(cleanLayoutUrl());
      }).catch(function(){
        var url=new URL(window.location.href);
        if(choice==='sidebar'){url.searchParams.set('layout','sidebar');url.searchParams.delete('fluid');}
        if(choice==='top'||choice==='top-fluid'){url.searchParams.set('layout','top');url.searchParams.set('fluid','1');}
        window.location.assign(url.toString());
      });
    }
    switcher.querySelectorAll('[data-layout-choice]').forEach(function(btn){
      btn.classList.toggle('is-active',btn.dataset.layoutChoice===activeKey);
      btn.addEventListener('click',function(event){
        if(event.button!==undefined&&event.button!==0)return;
        event.preventDefault();
        event.stopPropagation();
        applyLayoutChoice(btn.dataset.layoutChoice);
      });
    });
  }
  function getSavedLayoutChoice(){try{return localStorage.getItem('vfm_layout_choice')||'';}catch(e){return '';}}
  function applySavedLayoutFromStorage(){
    var url=new URL(window.location.href);
    if(url.searchParams.get('layout')==='top'&&!url.searchParams.has('fluid')){url.searchParams.set('fluid','1');window.location.replace(url.toString());return;}
  }
  function preserveLayoutOnInternalLinks(){
    var saved=getSavedLayoutChoice();
    var url=new URL(window.location.href);
    var layout=url.searchParams.get('layout');
    var fluid=url.searchParams.get('fluid');
    if(!layout) return;
    document.addEventListener('click',function(event){
      var link=event.target.closest('a[href]');
      if(!link||event.defaultPrevented||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey) return;
      var href=link.getAttribute('href');
      if(!href||href.startsWith('#')||href.startsWith('mailto:')||href.startsWith('tel:')||link.hasAttribute('download')||link.target) return;
      var next;
      try{next=new URL(link.href,window.location.href);}catch(e){return;}
      if(next.origin!==window.location.origin) return;
      if(url.searchParams.has('layout')){
        next.searchParams.set('layout',layout);
        if(fluid){next.searchParams.set('fluid',fluid);}else{next.searchParams.delete('fluid');}
        link.href=next.toString();
      }
    },true);
  }
  function initUniversalPageSearch(){
    var inputs=[];
    var headerInput=document.querySelector('[data-search-completion-input="header"]')||document.getElementById('topbarPageSearchInput');
    if(headerInput) inputs.push(headerInput);
    document.querySelectorAll('[data-search-completion-input="topbar"],[data-topnav-search]').forEach(function(input){if(inputs.indexOf(input)===-1)inputs.push(input);});
    if(!inputs.length) return;

    var highlightClass='vfm-topnav-highlight';
    var activeClass='vfm-search-active-match';
    var matches=[];
    var activeIndex=-1;

    function getScrollRoot(){
      return document.getElementById('main-content') || document.querySelector('main') || document.scrollingElement || document.documentElement;
    }
    function getSearchableNodes(){
      var root=getScrollRoot();
      var selector='h1,h2,h3,h4,td,th,p,li,a,button,label,span,[data-search-text]';
      return Array.prototype.slice.call(root.querySelectorAll(selector)).filter(function(el){
        if(el.closest('#topbarPageSearchResults,.vfm-topnav,[data-app-sidebar],script,style')) return false;
        var text=(el.dataset.searchText||el.textContent||'').replace(/\s+/g,' ').trim();
        if(text.length<2) return false;
        var rects=el.getClientRects();
        return rects.length>0;
      });
    }
    function clearHighlights(){
      document.querySelectorAll('.'+highlightClass+',.'+activeClass).forEach(function(el){
        el.classList.remove(highlightClass,activeClass);
        el.style.outline='';
        el.style.backgroundColor='';
      });
    }
    function ensurePanel(input){
      if(input.id==='topbarPageSearchInput') return document.getElementById('topbarPageSearchResults');
      var form=input.closest('form')||input.parentElement;
      if(!form) return null;
      var panel=form.querySelector('[data-universal-search-results]');
      if(!panel){
        panel=document.createElement('div');
        panel.setAttribute('data-universal-search-results','');
        panel.className='absolute left-0 right-0 top-full mt-2 max-h-72 overflow-y-auto rounded-lg border border-zinc-200 bg-white py-1 text-xs shadow-lg z-50 dark:border-zinc-700 dark:bg-zinc-800 hidden';
        form.appendChild(panel);
      }
      return panel;
    }
    function hidePanels(){
      document.querySelectorAll('#topbarPageSearchResults,[data-universal-search-results]').forEach(function(panel){panel.classList.add('hidden');panel.innerHTML='';});
      inputs.forEach(function(input){input.setAttribute('aria-expanded','false');});
    }
    function scrollToMatch(index){
      if(!matches.length) return;
      activeIndex=(index+matches.length)%matches.length;
      matches.forEach(function(el){el.classList.remove(activeClass);el.style.outline='';});
      var el=matches[activeIndex];
      el.classList.add(activeClass);
      el.style.outline='2px solid rgba(234,88,12,.75)';
      el.scrollIntoView({behavior:'smooth',block:'center',inline:'nearest'});
    }
    function renderPanel(input, query){
      var panel=ensurePanel(input);
      if(!panel) return;
      if(!query){panel.classList.add('hidden');panel.innerHTML='';return;}
      if(!matches.length){
        panel.innerHTML='<div class="px-3 py-3 text-center text-zinc-400">No matches found.</div>';
        panel.classList.remove('hidden');
        input.setAttribute('aria-expanded','true');
        return;
      }
      panel.innerHTML=matches.slice(0,8).map(function(el,i){
        var value=(el.dataset.searchText||el.textContent||'').replace(/\s+/g,' ').trim();
        var text=value.length>90?value.slice(0,87)+'...':value;
        var escapedValue=value.replace(/[&<>\"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});
        return '<button type="button" data-search-index="'+i+'" data-search-value="'+escapedValue+'" class="block w-full cursor-pointer px-3 py-2 text-left text-zinc-600 hover:bg-orange-50 hover:text-orange-700 dark:text-zinc-300 dark:hover:bg-orange-950/20 dark:hover:text-orange-300"><span class="font-semibold text-orange-600">'+(i+1)+'.</span> '+text.replace(/[&<>\"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];})+'</button>';
      }).join('')+(matches.length>8?'<div class="border-t border-zinc-100 px-3 py-1.5 text-[10px] text-zinc-400 dark:border-zinc-700">'+(matches.length-8)+' more match(es). Press Enter for next.</div>':'');
      panel.classList.remove('hidden');
      input.setAttribute('aria-expanded','true');
      panel.querySelectorAll('[data-search-index]').forEach(function(btn){
        btn.addEventListener('mousedown',function(e){e.preventDefault();input.value=btn.dataset.searchValue||'';});
        btn.addEventListener('click',function(){
          var selectedMatch=matches[Number(btn.dataset.searchIndex)||0];
          if(!selectedMatch) return;
          input.value=btn.dataset.searchValue||(selectedMatch.dataset.searchText||selectedMatch.textContent||'').replace(/\s+/g,' ').trim();
          runSearch(input);
        });
      });
    }
    function runSearch(input){
      var query=(input.value||'').trim().toLowerCase();
      clearHighlights();
      matches=[]; activeIndex=-1;
      if(query.length<2){renderPanel(input,'');return;}
      matches=getSearchableNodes().filter(function(el){
        return (el.dataset.searchText||el.textContent||'').replace(/\s+/g,' ').toLowerCase().indexOf(query)>-1;
      });
      matches.forEach(function(el){
        el.classList.add(highlightClass);
        el.style.backgroundColor='rgba(254,243,199,.9)';
      });
      renderPanel(input,query);
      if(matches[0]) scrollToMatch(0);
    }
    inputs.forEach(function(input){
      input.setAttribute('autocomplete','off');
      input.setAttribute('role','combobox');
      input.setAttribute('aria-expanded','false');
      var timer=null;
      input.addEventListener('input',function(){clearTimeout(timer);timer=setTimeout(function(){runSearch(input);},120);});
      input.addEventListener('keydown',function(e){
        if(e.key==='Escape'){input.value='';clearHighlights();hidePanels();return;}
        if(e.key==='Enter'){e.preventDefault();if(matches.length)scrollToMatch(activeIndex+1);else runSearch(input);return;}
        if(e.key==='ArrowDown'){e.preventDefault();scrollToMatch(activeIndex+1);return;}
        if(e.key==='ArrowUp'){e.preventDefault();scrollToMatch(activeIndex-1);return;}
      });
      input.addEventListener('focus',function(){if((input.value||'').trim().length>=2)runSearch(input);});
    });
    document.addEventListener('click',function(e){
      var inHeader=!!e.target.closest('#topbarPageSearchWrapper');
      var inTopnav=!!(e.target.closest('form')&&e.target.closest('form').querySelector('[data-topnav-search]'));
      if(!inHeader&&!inTopnav) hidePanels();
    });
  }
  ready(function(){
    applySavedLayoutFromStorage();
    preserveLayoutOnInternalLinks();
    initLayoutSwitcher();
    initUniversalPageSearch();
    var nav=document.querySelector('[data-top-navigation]');
    if(!nav) return;
    function syncTopnavScrolled(){nav.classList.toggle('is-scrolled',(window.scrollY||document.documentElement.scrollTop||0)>2);}
    syncTopnavScrolled();
    window.addEventListener('scroll',syncTopnavScrolled,{passive:true});
    var toggle=nav.querySelector('[data-topnav-toggle]');
    if(toggle){toggle.addEventListener('click',function(){var open=nav.classList.toggle('is-open');toggle.setAttribute('aria-expanded',open?'true':'false');});}
    nav.querySelectorAll('[data-topnav-dropdown]').forEach(function(btn){btn.addEventListener('click',function(e){e.stopPropagation();var dd=btn.closest('.vfm-topnav__dropdown');nav.querySelectorAll('.vfm-topnav__dropdown.is-open').forEach(function(x){if(x!==dd)x.classList.remove('is-open')});dd.classList.toggle('is-open');});});
    var profile=nav.querySelector('[data-topnav-profile]');
    if(profile){profile.addEventListener('click',function(e){e.stopPropagation();var wrap=profile.closest('.vfm-topnav__profile');var open=wrap.classList.toggle('is-open');profile.setAttribute('aria-expanded',open?'true':'false');});}
    var notificationToggle=nav.querySelector('[data-topnav-notification-toggle]');
    if(notificationToggle){notificationToggle.addEventListener('click',function(e){e.stopPropagation();var wrap=notificationToggle.closest('.vfm-topnav__notifications');nav.querySelectorAll('.vfm-topnav__notifications.is-open').forEach(function(x){if(x!==wrap)x.classList.remove('is-open')});wrap.classList.toggle('is-open');});}
    var liveToggle=nav.querySelector('#liveToggle');
    if(liveToggle){liveToggle.addEventListener('click',function(){var checked=!liveToggle.hasAttribute('data-checked');liveToggle.toggleAttribute('data-checked',checked);liveToggle.setAttribute('aria-checked',checked?'true':'false');});}
    document.addEventListener('click',function(){nav.querySelectorAll('.is-open').forEach(function(x){if(!x.matches('.vfm-topnav'))x.classList.remove('is-open')});});
    document.addEventListener('keydown',function(e){if(e.key==='Escape'){nav.classList.remove('is-open');nav.querySelectorAll('.is-open').forEach(function(x){x.classList.remove('is-open')});}});
    var path=location.pathname; nav.querySelectorAll('[data-topnav-link], .vfm-topnav__dropdown-menu a').forEach(function(a){var href=a.getAttribute('href'); if(href&&href!=='/'&&path.indexOf(href)===0)a.setAttribute('data-current','');});
  });
})();
