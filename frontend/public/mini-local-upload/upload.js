(() => {
  'use strict';

  const form = document.getElementById('upload-form');
  const input = document.getElementById('file');
  const fileName = document.getElementById('file-name');
  const pickerLabel = document.getElementById('picker-label');
  const upload = document.getElementById('upload');
  const status = document.getElementById('status');
  const returnButton = document.getElementById('return');
  const returnHint = document.getElementById('return-hint');
  const returnAdvice = '请点左上角返回小程序。';
  const restartAdvice = '选件已失效，请返回小程序重新打开。';
  let ticket = window.location.hash.slice(1);
  let uploading = false;

  function showStatus(message, kind) {
    status.hidden = false;
    status.dataset.kind = kind;
    status.textContent = message;
  }

  function finish(message, success) {
    ticket = '';
    form.hidden = true;
    showStatus(message, success ? 'success' : 'error');
    returnButton.hidden = !success;
    returnHint.hidden = false;
    if (success && typeof window.wx?.miniProgram?.navigateBack !== 'function') {
      const sdk = document.createElement('script');
      sdk.src = 'https://res.wx.qq.com/open/js/jweixin-1.6.0.js';
      sdk.async = true;
      sdk.referrerPolicy = 'no-referrer';
      document.head.append(sdk);
    }
  }

  try {
    window.history.replaceState(null, '', window.location.pathname);
  } catch {
    finish(restartAdvice, false);
    return;
  }
  if (!/^[A-Za-z0-9_-]{43}$/.test(ticket)) {
    finish(restartAdvice, false);
    return;
  }
  form.hidden = false;

  input.addEventListener('change', () => {
    const file = input.files[0];
    fileName.textContent = file ? file.name : '';
    fileName.hidden = !file;
    pickerLabel.textContent = file ? '更换文件' : '浏览手机文件';
    upload.disabled = !file || uploading;
    status.hidden = true;
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const file = input.files[0];
    if (!file || !ticket || uploading) return;
    uploading = true;
    upload.disabled = true;
    input.disabled = true;
    upload.textContent = '正在上传…';
    form.setAttribute('aria-busy', 'true');
    showStatus('文件正在上传，请留在当前页面。', 'progress');

    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 120000);
    try {
      const fileData = new FormData();
      fileData.append('file', file);
      const response = await fetch('/api/mini/local-upload/file', {
        method: 'POST',
        credentials: 'omit',
        cache: 'no-store',
        headers: { 'X-Print-Upload-Ticket': ticket },
        body: fileData,
        signal: controller.signal,
      });
      if (response.status === 409) {
        finish('上次选的文件已上传，请返回打印页核对文件名。', true);
        return;
      }
      if ([401, 404, 410].includes(response.status)) {
        finish(restartAdvice, false);
        return;
      }
      if (response.status === 429) {
        showStatus('上传请求太频繁，请稍后重试。', 'error');
        return;
      }
      const data = await response.json().catch(() => null);
      if (response.status === 201 && data?.uploaded === true) {
        finish('上传成功，可以返回打印页。', true);
        return;
      }
      const knownError = [400, 413, 415, 422, 425, 503].includes(response.status) && typeof data?.detail === 'string';
      showStatus(knownError ? data.detail : '暂时无法上传，请重试。', 'error');
    } catch (error) {
      showStatus(error?.name === 'AbortError' ? '上传超时，请重试。' : '网络连接失败，请重试。', 'error');
    } finally {
      window.clearTimeout(timeout);
      uploading = false;
      upload.disabled = !input.files[0];
      input.disabled = false;
      upload.textContent = '上传文件';
      form.removeAttribute('aria-busy');
    }
  });

  returnButton.addEventListener('click', () => {
    if (returnButton.disabled) return;
    const navigation = window.wx?.miniProgram;
    const adviseReturn = () => {
      returnButton.disabled = false;
      returnHint.textContent = returnAdvice;
    };
    if (typeof navigation?.navigateBack !== 'function') {
      adviseReturn();
      return;
    }
    returnButton.disabled = true;
    try {
      navigation.navigateBack({ delta: 1, fail: adviseReturn });
    } catch {
      adviseReturn();
    }
  });
})();
