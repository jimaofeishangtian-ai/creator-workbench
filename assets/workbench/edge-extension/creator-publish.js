(() => {
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const visible = element => element && element.getClientRects().length &&
    getComputedStyle(element).visibility !== 'hidden';
  const textNode = (text, selector = 'button,span,div,label') =>
    [...document.querySelectorAll(selector)].find(element => visible(element) && element.textContent.trim() === text);
  const button = (text, scope = document) =>
    [...scope.querySelectorAll('button')].find(element => visible(element) && !element.disabled && element.textContent.trim() === text);

  async function until(find, message, timeout = 16000) {
    const end = Date.now() + timeout;
    while (Date.now() < end) {
      const value = find();
      if (value) return value;
      await wait(240);
    }
    throw new Error(message);
  }

  async function bridge(run, type, extra = {}) {
    const reply = await chrome.runtime.sendMessage({type: 'creator-' + type, run, ...extra});
    if (!reply?.ok) throw new Error(reply?.message || '浏览器与工作台的连接已断开');
    return reply.result;
  }

  async function setMedia(run, input, kind, size, name) {
    const parts = [];
    let total = 0;
    while (total < size) {
      const data = await bridge(run, 'media', {kind, offset: total});
      const bytes = Uint8Array.from(atob(data), value => value.charCodeAt(0));
      if (!bytes.length || total + bytes.length > size) throw new Error('视频或封面的大小已变更');
      parts.push(bytes);
      total += bytes.length;
    }
    const upload = new DataTransfer();
    upload.items.add(new File(parts, name, {type: kind === 'video' ? 'video/' + ({
      mov: 'quicktime', webm: 'webm', m4v: 'x-m4v',
    }[name.split('.').pop().toLowerCase()] || 'mp4') : 'image/jpeg'}));
    input.files = upload.files;
    input.dispatchEvent(new Event('change', {bubbles: true}));
  }

  const titleField = 'input[placeholder*="填写作品标题"]';
  const editorField = '[contenteditable="true"][data-slate-editor="true"]';
  const coverBox = label => [...document.querySelectorAll('[class*="coverControl-"]')]
    .find(node => node.innerText.includes(label));
  const coverEditor = () => [...document.querySelectorAll('[class*="buttons-"]')]
    .find(node => button('完成', node) && (button('设置横封面', node) || button('设置竖封面', node)));

  async function fillCopy(copy) {
    const title = await until(() => document.querySelector(titleField), '没有找到作品标题栏，请打开创作者中心核对。');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(title, copy.title);
    title.dispatchEvent(new Event('input', {bubbles: true}));
    const editor = await until(() => document.querySelector(editorField), '没有找到作品简介栏。');
    editor.focus();
    const insert = value => document.execCommand('insertText', false, value);
    if (!insert(copy.description)) throw new Error('自动填写简介失败，请在投稿页核对。');
    const applied = tag => [...editor.querySelectorAll('[contenteditable="false"]')]
      .some(node => node.innerText.trim() === '#' + tag);
    for (const tag of copy.tags) {
      const add = await until(() => textNode('#添加话题'), '没有找到添加话题入口。');
      add.click();
      if (!insert(tag)) throw new Error('自动填写话题失败。');
      const option = await until(() => textNode(tag, '[class*="tag-hash-view-name-"]'),
        '平台未找到话题 #' + tag + '，请在投稿页核对。', 7000);
      option.click();
      await until(() => applied(tag), '平台未确认话题 #' + tag);
    }
    if (title.value !== copy.title || !editor.innerText.includes(copy.description) ||
        copy.tags.some(tag => !applied(tag))) throw new Error('平台未完整保留投稿文案。');
  }

  async function fillCovers(run, plan) {
    const landscape = await until(() => coverBox('横封面4:3'), '未找到横封面栏。');
    const control = [...landscape.querySelectorAll('div')].find(e => e.textContent.trim() === '选择封面');
    if (!control) throw new Error('未找到选择封面的入口。');
    control.click();
    const uploadCover = async kind => {
      const input = await until(() => {
        const tips = document.querySelector('[class*="upload-tips-"]');
        return tips?.parentElement?.querySelector('input.semi-upload-hidden-input');
      }, '找不到自定义封面上传控件。');
      await setMedia(run, input, kind, plan.covers[kind], kind + '.jpg');
    };
    await uploadCover('landscape');
    const portrait = await until(() => button('设置竖封面'), '没有找到竖版封面入口。');
    portrait.click();
    await until(() => textNode('竖封面预览（3:4）'), '未打开竖版封面编辑器。');
    await uploadCover('portrait');
    const apply = await until(() => coverEditor() && button('完成', coverEditor()), '未找到封面保存按钮。');
    apply.click();
    await until(() => ['横封面4:3','竖封面3:4'].every(label => {
      const image = coverBox(label)?.querySelector('img');
      return image?.complete && image.naturalWidth > 0;
    }), '无法确认两张封面均已保存。');
  }

  async function fillOptions(copy) {
    const privacy = await until(() => textNode(copy.visibility, 'label'), '没有找到目标可见范围。');
    privacy.click();
    if (!privacy.querySelector('input')?.checked) throw new Error('可见范围设置未生效。');
    if (copy.ai_label) {
      const select = await until(() => textNode('请选择自主声明'), '未找到作品声明设置。');
      select.click();
      const aiLabel = await until(() => textNode('内容由AI生成') || textNode('内容由 AI 生成'),
                                  '无法自动确认 AI 声明，请在官方投稿页核对。');
      aiLabel.click();
      const accept = await until(() => button('确定'), '未找到作品声明确认按钮。');
      accept.click();
      await until(() => !textNode('请选择自主声明') && textNode('内容由AI生成'), '无法核对 AI 生成声明已保存。');
    }
  }

  globalThis.AIWorkbenchCreatorPost = async (run, plan) => {
    let sending = false;
    const stage = (state, message) => bridge(run, 'stage', {body: {state, message}});
    try {
      const input = await until(() => document.querySelector('input[type="file"][accept*="video/mp4"]'),
        '未找到视频上传框，请检查创作者中心登录状态。');
      if (textNode('继续编辑')) throw new Error('当前账号有未发布的视频，请先在创作者中心处理该稿件。');
      await stage('running', '正在从工作台读取成片并上传');
      await setMedia(run, input, 'video', plan.video.size, plan.video.name);
      await fillCopy(plan.copy);
      await until(() => textNode('预览视频') && !textNode('取消上传'), '视频上传未完成，请检查官方投稿页。', 15 * 60 * 1000);
      await fillCovers(run, plan);
      await fillOptions(plan.copy);
      if ((await bridge(run, 'verify')).handle !== plan.handle) throw new Error('登录账号已变化，投稿已停止。');
      const saveDraft = plan.copy.mode === 'draft';
      const submit = await until(() => button(saveDraft ? '暂存离开' : '发布'), '找不到可用的投稿按钮。');
      await stage('sending', saveDraft ? '正在等待创作者中心确认暂存' : '已开始提交，正在等待平台回执');
      sending = true;
      submit.click();
      if (saveDraft) {
        await until(() => textNode('继续编辑'), '暂存结果待核对，请检查创作者中心上传页。', 40000);
        await stage('drafted', '视频已上传并暂存，可在抖音创作者中心继续编辑');
        return;
      }
      await until(() => textNode('发布成功') || textNode('作品发布成功') ||
        textNode('投稿成功') || (location.pathname.includes('/manage') && document.body.innerText.includes(plan.copy.title)),
        '投稿结果待核对，请先查看创作者中心作品列表。', 40000);
      await stage('submitted', '创作者中心已受理投稿，审核与作品可见状态以平台为准');
    } catch (error) {
      await stage(sending ? 'unknown' : 'failed',
        (error.message || '投稿中断，请检查创作者中心页面').slice(0, 180)).catch(() => {});
    }
  };
})();
