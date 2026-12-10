import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { Video } from 'lucide-react';

const key = 'aw-recording';
const context = createContext({ active: false, text: (value: string) => value, name: (value: string) => value, toggle: () => {} });

export function screenText(value: string) {
  return value
    .replace(/https?:\/\/\S+|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)/gi, '【联系信息已隐藏】')
    .replace(/@[^@\s，。！？：,;；、“”<>]{1,40}/g, '@用户');
}

function screenName(value: string) {
  let code = 0;
  for (const char of value.normalize('NFKC')) {
    code = (Math.imul(code, 31) + char.codePointAt(0)!) >>> 0;
  }
  return '用户 ' + code.toString(36).slice(-5).padStart(5, '0').toUpperCase();
}

export function RecordingProvider({ children }: { children: ReactNode }) {
  const [active, setActive] = useState(() => localStorage.getItem(key) === 'true');
  useEffect(() => {
    localStorage.setItem(key, String(active));
  }, [active]);
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (event.repeat || event.isComposing || !event.shiftKey || event.ctrlKey || event.altKey || event.metaKey || event.code !== 'KeyR') return;
      if (event.target instanceof Element && event.target.closest('input,textarea,select,[contenteditable]')) return;
      event.preventDefault();
      setActive(value => !value);
    }
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, []);
  const value = useMemo(() => ({
    active, text: active ? screenText : (value: string) => value,
    name: active ? screenName : (value: string) => value,
    toggle: () => setActive(value => !value),
  }), [active]);
  return <context.Provider value={value}>{children}</context.Provider>;
}

export const useRecording = () => useContext(context);

export function RecordingButton() {
  const { active, toggle } = useRecording();
  return <button className="button recording-button" type="button" aria-pressed={active}
    title="隐藏抖音评论昵称、提及和联系信息（Shift + R）" onClick={toggle}>
    <Video size={16} />{active ? '录屏中' : '录屏模式'}
  </button>;
}

