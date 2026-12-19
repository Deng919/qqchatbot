const {chromium}=require('playwright'),assert=require('node:assert/strict');const url=process.argv[2],candidateId=Number(process.argv[3]||1),candidateTitle=process.argv[4]||'桌面导航收藏验证';
(async()=>{const b=await chromium.launch({headless:true});try{
 const context=await b.newContext({viewport:{width:1280,height:820}});await context.request.post(url+'/login',{form:{password:'navigation-test-password'}});const p=await context.newPage(),errors=[];p.on('pageerror',e=>errors.push(e.message));p.setDefaultTimeout(7000);await p.goto(url+'/desktop-workspace');
 async function active(){await p.locator('iframe[aria-hidden=false]').waitFor();return(await p.locator('iframe[aria-hidden=false]').elementHandle()).contentFrame()}
 const reports=await active();await p.evaluate(()=>QQDesktopNavigation.navigate('/settings'));await p.waitForFunction(()=>location.hash.startsWith('#/settings'));const settings=await active();await settings.locator('[data-settings-section=ai]').click();await settings.locator('#nav-reports').click();await p.waitForFunction(()=>location.hash.startsWith('#/reports'));await reports.locator('#nav-settings').click();await p.waitForFunction(()=>location.hash.startsWith('#/settings'));await settings.locator('[data-settings-section=features]').click();await settings.waitForFunction(()=>!document.querySelector('[data-settings-panel=features]').hidden);assert.ok((await settings.evaluate(()=>location.search)).includes('section=features'));
 // Section navigation stays in place; only the main workspace navigation slides.
 await settings.locator('[data-settings-section=updates]').click();await p.waitForFunction(()=>location.hash.startsWith('#/desktop-updates'));const updates=await active();
 assert.equal(await updates.locator('#main-content').evaluate(node=>getComputedStyle(node).transform),'none','section navigation must not slide the incoming page');
 assert.equal(await p.locator('iframe[aria-hidden=false]').count(),1,'section navigation keeps one active page');
 await p.evaluate(()=>QQDesktopNavigation.navigate('/settings'));await p.waitForFunction(()=>location.hash.startsWith('#/settings'));const settingsAgain=await active();
 await settingsAgain.locator('[data-settings-section=features]').click();await settingsAgain.waitForFunction(()=>!document.querySelector('[data-settings-panel=features]').hidden);
 // Successful cross-page changes refresh data without reconstructing the retained document.
 const existing=await(await context.request.get(url+'/api/bookmarks?status=all&kind=resource')).json();for(const item of existing.items.filter(x=>x.snapshot.title===candidateTitle))await context.request.delete(url+'/api/bookmarks/'+item.bookmark_id+'?expected_revision='+item.revision);
 await p.evaluate(()=>QQDesktopNavigation.navigate('/bookmarks'));await p.waitForFunction(()=>location.hash.startsWith('#/bookmarks'));const bookmarks=await active();await bookmarks.waitForFunction(()=>!document.getElementById('bookmarks-list').hasAttribute('aria-busy'));await bookmarks.evaluate(()=>window.liveBookmarkList=document.getElementById('bookmarks-list'));
 await p.evaluate(()=>QQDesktopNavigation.navigate('/search'));await p.waitForFunction(()=>location.hash.startsWith('#/search'));const search=await active();assert.equal(await bookmarks.locator('.bookmark-item').filter({hasText:candidateTitle}).count(),0);await search.evaluate(id=>api('POST','/api/bookmarks',{kind:'resource',candidate_id:id}),candidateId);await p.evaluate(()=>QQDesktopNavigation.navigate('/bookmarks',{reuse:true}));await bookmarks.locator('.bookmark-item').filter({hasText:candidateTitle}).waitFor();assert.ok(await bookmarks.evaluate(()=>liveBookmarkList===document.getElementById('bookmarks-list')));
 // Expired first visits authenticate in the living page, then retry the requested destination.
 await context.clearCookies();
 await p.evaluate(()=>QQDesktopNavigation.navigate('/groups'));
 const dialog=bookmarks.locator('#session-login-dialog'),password=dialog.getByLabel('QQ Digest 本地密码');
 await password.waitFor();
 assert.ok(p.url().includes('/desktop-workspace'));
 const submit=dialog.getByRole('button',{name:'重新登录',exact:true});
 await submit.click();
 await dialog.getByRole('status').filter({hasText:'无需填写 QQ 或微信密码'}).waitFor();
 await dialog.getByRole('button',{name:'稍后登录'}).click();
 await dialog.waitFor({state:'hidden'});
 await p.evaluate(()=>QQDesktopNavigation.navigate('/groups'));
 await password.fill('incorrect');
 await submit.click();
 await dialog.getByRole('status').filter({hasText:'本地密码错误'}).waitFor();
 await password.fill('navigation-test-password');
 await submit.click();
 await p.waitForFunction(()=>location.hash.startsWith('#/groups'));
 assert.equal(await p.locator('#desktop-pages').count(),1);
 // A second window can restore login. Only a successful authenticated read dismisses the prompt.
 const groups=await active();
 await context.clearCookies();
 await groups.evaluate(()=>api('GET','/api/runtime-state').catch(()=>{}));
 const prompt=groups.locator('#session-login-dialog');
 await prompt.waitFor();
 await groups.evaluate(()=>checkStorageHandoff());
 await context.request.post(url+'/login',{form:{password:'navigation-test-password'}});
 await groups.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await prompt.waitFor({state:'hidden'});
 assert.ok(p.url().includes('#/groups'));
 // Distinct server templates must keep their identity after the host itself is reloaded.
 const identity=await context.newPage();await identity.goto(url+'/desktop-workspace');await identity.locator('iframe[aria-hidden=false]').waitFor();
 await identity.evaluate(()=>QQDesktopNavigation.navigate('/bookmarks'));await identity.waitForFunction(()=>location.hash.startsWith('#/bookmarks'));
 await identity.evaluate(()=>QQDesktopNavigation.navigate('/bookmarks?view=knowledge'));await identity.waitForTimeout(250);
 await identity.evaluate(()=>QQDesktopNavigation.navigate('/search'));await identity.waitForFunction(()=>location.hash.startsWith('#/search'));
 await identity.reload();await identity.locator('iframe[aria-hidden=false]').waitFor();await identity.goBack();await identity.waitForTimeout(250);await identity.goBack();await identity.waitForTimeout(250);
 const restored=await(await identity.locator('iframe[aria-hidden=false]').elementHandle()).contentFrame();assert.equal(await restored.locator('#bookmarks-list').count(),1,'history after host reload restores the saved-bookmarks template');
 assert.deepEqual(errors,[]);console.log('Explicit settings query, cross-page bookmark freshness, reauthentication and cross-reload template identity verified.');
 // Accelerate only the host timeout, not browser/data behavior, to exercise a real late document.
 const slow=await b.newContext();await slow.request.post(url+'/login',{form:{password:'navigation-test-password'}});let requests=0;await slow.route('**/collect',async route=>{requests++;if(requests===1)await new Promise(r=>setTimeout(r,300));await route.continue().catch(()=>{});});const q=await slow.newPage();await q.goto(url+'/desktop-workspace');await q.locator('iframe[aria-hidden=false]').waitFor();await q.evaluate(()=>{const native=setTimeout;let accelerated=false;window.setTimeout=(fn,ms,...rest)=>{if(ms===20000&&!accelerated){accelerated=true;return native(fn,100,...rest);}return native(fn,ms,...rest);};});assert.equal(await q.evaluate(()=>QQDesktopNavigation.navigate('/collect')),false);await q.waitForTimeout(350);await q.locator('#desktop-loading button').click();await q.waitForFunction(()=>location.hash.startsWith('#/collect'));assert.equal(requests,2,'retry creates a fresh request after a failed record');console.log('Late loading timeout followed by successful retry verified.');
}finally{await b.close()}})().catch(e=>{console.error(e.stack);process.exit(1)});
