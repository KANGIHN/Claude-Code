'use strict';

const { Plugin, PluginSettingTab, Setting, ItemView, WorkspaceLeaf, Notice, Modal, TFile, normalizePath } = require('obsidian');

const VIEW_TYPE = 'claude-manager-view';
const DEFAULT_SETTINGS = {
  apiKey: '',
  model: 'claude-sonnet-4-6',
  maxTokens: 4096,
};

// ──────────────────────────────────────────────
// Claude API
// ──────────────────────────────────────────────
async function callClaude(apiKey, model, maxTokens, messages, tools) {
  const body = { model, max_tokens: maxTokens, messages };
  if (tools && tools.length) body.tools = tools;

  const res = await fetch('https://api.anthropic.com/v1/messages', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-api-key': apiKey,
      'anthropic-version': '2023-06-01',
    },
    body: JSON.stringify(body),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error?.message || `API error ${res.status}`);
  }
  return res.json();
}

// ──────────────────────────────────────────────
// Tool definitions
// ──────────────────────────────────────────────
const TOOLS = [
  {
    name: 'list_files',
    description: 'vault 내 파일/폴더 목록을 조회합니다.',
    input_schema: {
      type: 'object',
      properties: {
        folder: { type: 'string', description: '조회할 폴더 경로. 비우면 루트 전체.' },
      },
    },
  },
  {
    name: 'read_file',
    description: '파일 내용을 읽습니다.',
    input_schema: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '읽을 파일 경로 (예: folder/note.md)' },
      },
      required: ['path'],
    },
  },
  {
    name: 'create_file',
    description: '새 마크다운 파일을 생성합니다.',
    input_schema: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '생성할 파일 경로 (예: folder/note.md)' },
        content: { type: 'string', description: '파일 내용' },
      },
      required: ['path', 'content'],
    },
  },
  {
    name: 'update_file',
    description: '기존 파일 내용을 수정합니다.',
    input_schema: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '수정할 파일 경로' },
        content: { type: 'string', description: '새 파일 내용' },
      },
      required: ['path', 'content'],
    },
  },
  {
    name: 'delete_file',
    description: '파일을 삭제합니다.',
    input_schema: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '삭제할 파일 경로' },
      },
      required: ['path'],
    },
  },
  {
    name: 'search_vault',
    description: 'vault 내 파일 내용에서 키워드를 검색합니다.',
    input_schema: {
      type: 'object',
      properties: {
        query: { type: 'string', description: '검색할 키워드' },
      },
      required: ['query'],
    },
  },
  {
    name: 'get_active_file',
    description: '현재 편집 중인 파일의 경로와 내용을 가져옵니다.',
    input_schema: { type: 'object', properties: {} },
  },
  {
    name: 'create_folder',
    description: '새 폴더를 생성합니다.',
    input_schema: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '생성할 폴더 경로' },
      },
      required: ['path'],
    },
  },
];

// ──────────────────────────────────────────────
// Tool executor
// ──────────────────────────────────────────────
async function executeTool(app, name, input) {
  const vault = app.vault;

  if (name === 'list_files') {
    const folder = input.folder || '';
    const files = vault.getFiles();
    const filtered = folder
      ? files.filter(f => f.path.startsWith(folder))
      : files;
    const dirs = new Set();
    filtered.forEach(f => {
      const parts = f.path.split('/');
      if (parts.length > 1) dirs.add(parts.slice(0, -1).join('/'));
    });
    const result = [
      ...Array.from(dirs).sort().map(d => `📁 ${d}/`),
      ...filtered.sort((a, b) => a.path.localeCompare(b.path)).map(f => `📄 ${f.path}`),
    ];
    return result.length ? result.join('\n') : '(비어 있음)';
  }

  if (name === 'read_file') {
    const file = vault.getAbstractFileByPath(normalizePath(input.path));
    if (!file || !(file instanceof TFile)) return `오류: 파일을 찾을 수 없습니다 - ${input.path}`;
    return await vault.read(file);
  }

  if (name === 'create_file') {
    const filePath = normalizePath(input.path);
    const existing = vault.getAbstractFileByPath(filePath);
    if (existing) return `오류: 이미 존재하는 파일입니다 - ${input.path}`;
    // Create parent folders if needed
    const parts = filePath.split('/');
    if (parts.length > 1) {
      const folderPath = parts.slice(0, -1).join('/');
      const folder = vault.getAbstractFileByPath(folderPath);
      if (!folder) await vault.createFolder(folderPath);
    }
    await vault.create(filePath, input.content);
    return `파일 생성 완료: ${input.path}`;
  }

  if (name === 'update_file') {
    const file = vault.getAbstractFileByPath(normalizePath(input.path));
    if (!file || !(file instanceof TFile)) return `오류: 파일을 찾을 수 없습니다 - ${input.path}`;
    await vault.modify(file, input.content);
    return `파일 수정 완료: ${input.path}`;
  }

  if (name === 'delete_file') {
    const file = vault.getAbstractFileByPath(normalizePath(input.path));
    if (!file) return `오류: 파일을 찾을 수 없습니다 - ${input.path}`;
    await vault.trash(file, true);
    return `파일 삭제 완료: ${input.path}`;
  }

  if (name === 'search_vault') {
    const query = input.query.toLowerCase();
    const files = vault.getMarkdownFiles();
    const results = [];
    for (const file of files) {
      const content = await vault.read(file);
      if (content.toLowerCase().includes(query)) {
        const lines = content.split('\n');
        const matched = lines
          .filter(l => l.toLowerCase().includes(query))
          .slice(0, 3)
          .map(l => `  > ${l.trim()}`);
        results.push(`📄 ${file.path}\n${matched.join('\n')}`);
      }
      if (results.length >= 10) break;
    }
    return results.length ? results.join('\n\n') : '검색 결과 없음';
  }

  if (name === 'get_active_file') {
    const activeFile = app.workspace.getActiveFile();
    if (!activeFile) return '현재 열린 파일이 없습니다.';
    const content = await vault.read(activeFile);
    return `경로: ${activeFile.path}\n\n${content}`;
  }

  if (name === 'create_folder') {
    const folderPath = normalizePath(input.path);
    const existing = vault.getAbstractFileByPath(folderPath);
    if (existing) return `이미 존재하는 폴더입니다: ${input.path}`;
    await vault.createFolder(folderPath);
    return `폴더 생성 완료: ${input.path}`;
  }

  return `알 수 없는 도구: ${name}`;
}

// ──────────────────────────────────────────────
// Sidebar View
// ──────────────────────────────────────────────
class ClaudeView extends ItemView {
  constructor(leaf, plugin) {
    super(leaf);
    this.plugin = plugin;
    this.messages = [];
    this.isLoading = false;
  }

  getViewType() { return VIEW_TYPE; }
  getDisplayText() { return 'Claude Manager'; }
  getIcon() { return 'bot'; }

  async onOpen() {
    this.containerEl.addClass('claude-manager-view');
    this.render();
  }

  render() {
    const root = this.containerEl;
    root.empty();

    // Header
    const header = root.createDiv('cm-header');
    header.createSpan({ text: '🤖 Claude File Manager', cls: 'cm-title' });
    const clearBtn = header.createEl('button', { text: '🗑', cls: 'cm-icon-btn', title: '대화 초기화' });
    clearBtn.onclick = () => { this.messages = []; this.render(); };

    // Messages
    this.msgContainer = root.createDiv('cm-messages');
    if (!this.messages.length) {
      const welcome = this.msgContainer.createDiv('cm-welcome');
      welcome.createDiv({ text: '🤖', cls: 'cm-welcome-icon' });
      welcome.createDiv({ text: 'Obsidian 파일을 자연어로 관리하세요', cls: 'cm-welcome-title' });
      const examples = [
        '오늘 일기 파일 만들어줘',
        '전체 파일 목록 보여줘',
        '"프로젝트" 관련 파일 찾아줘',
        '현재 파일 요약해줘',
      ];
      const chips = welcome.createDiv('cm-chips');
      examples.forEach(ex => {
        const chip = chips.createEl('button', { text: ex, cls: 'cm-chip' });
        chip.onclick = () => { this.inputEl.value = ex; this.sendMessage(); };
      });
    } else {
      this.messages.forEach(msg => this.renderMessage(msg));
    }

    if (this.isLoading) {
      const loading = this.msgContainer.createDiv('cm-loading');
      loading.createDiv({ cls: 'cm-dot' });
      loading.createDiv({ cls: 'cm-dot' });
      loading.createDiv({ cls: 'cm-dot' });
    }

    this.msgContainer.scrollTop = this.msgContainer.scrollHeight;

    // Input area
    const inputArea = root.createDiv('cm-input-area');
    this.inputEl = inputArea.createEl('textarea', {
      placeholder: '메시지 입력... (예: 오늘 회의록 파일 만들어줘)',
      cls: 'cm-input',
    });
    this.inputEl.rows = 2;
    this.inputEl.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); this.sendMessage(); }
    });
    const sendBtn = inputArea.createEl('button', { text: '전송', cls: 'cm-send-btn' });
    sendBtn.onclick = () => this.sendMessage();

    if (!this.plugin.settings.apiKey) {
      const warn = root.createDiv('cm-warn');
      warn.innerHTML = '⚠️ API 키가 설정되지 않았습니다.<br><a>설정 열기</a>';
      warn.querySelector('a').onclick = () => {
        (this.app).setting.open();
        (this.app).setting.openTabById('obsidian-claude-manager');
      };
    }
  }

  renderMessage(msg) {
    const isUser = msg.role === 'user';
    const bubble = this.msgContainer.createDiv(isUser ? 'cm-bubble cm-user' : 'cm-bubble cm-assistant');

    if (!isUser) {
      bubble.createSpan({ text: '🤖 ', cls: 'cm-role-icon' });
    }

    const textDiv = bubble.createDiv('cm-bubble-text');

    if (typeof msg.content === 'string') {
      this.renderMarkdown(textDiv, msg.content);
    } else if (Array.isArray(msg.content)) {
      msg.content.forEach(block => {
        if (block.type === 'text') {
          this.renderMarkdown(textDiv, block.text);
        } else if (block.type === 'tool_use') {
          const toolDiv = textDiv.createDiv('cm-tool-call');
          toolDiv.createSpan({ text: `🔧 ${block.name}`, cls: 'cm-tool-name' });
          const inputStr = JSON.stringify(block.input, null, 2);
          if (inputStr !== '{}') {
            toolDiv.createEl('pre', { text: inputStr, cls: 'cm-tool-input' });
          }
        } else if (block.type === 'tool_result') {
          const resDiv = textDiv.createDiv('cm-tool-result');
          resDiv.createSpan({ text: '✅ 결과', cls: 'cm-tool-res-label' });
          const content = Array.isArray(block.content) ? block.content.map(c => c.text).join('') : block.content;
          resDiv.createEl('pre', { text: content, cls: 'cm-tool-res-text' });
        }
      });
    }

    if (isUser) {
      bubble.createSpan({ text: ' 🧑', cls: 'cm-role-icon' });
    }
  }

  renderMarkdown(el, text) {
    // Basic markdown rendering
    const lines = text.split('\n');
    let inCode = false;
    let codeBuf = [];

    lines.forEach(line => {
      if (line.startsWith('```')) {
        if (inCode) {
          el.createEl('pre', { text: codeBuf.join('\n'), cls: 'cm-code' });
          codeBuf = [];
          inCode = false;
        } else {
          inCode = true;
        }
        return;
      }
      if (inCode) { codeBuf.push(line); return; }

      if (line.startsWith('### ')) { el.createEl('h4', { text: line.slice(4) }); return; }
      if (line.startsWith('## ')) { el.createEl('h3', { text: line.slice(3) }); return; }
      if (line.startsWith('# ')) { el.createEl('h2', { text: line.slice(2) }); return; }
      if (line.startsWith('- ') || line.startsWith('* ')) { el.createEl('li', { text: line.slice(2) }); return; }
      if (!line.trim()) { el.createEl('br'); return; }
      el.createEl('p', { text: line });
    });

    if (inCode && codeBuf.length) {
      el.createEl('pre', { text: codeBuf.join('\n'), cls: 'cm-code' });
    }
  }

  async sendMessage() {
    const text = this.inputEl?.value?.trim();
    if (!text || this.isLoading) return;
    if (!this.plugin.settings.apiKey) {
      new Notice('Claude API 키를 먼저 설정해주세요.');
      return;
    }

    this.inputEl.value = '';
    this.messages.push({ role: 'user', content: text });
    this.isLoading = true;
    this.render();

    try {
      // Agentic loop: keep calling until stop_reason is 'end_turn'
      let apiMessages = this.messages.map(m => ({
        role: m.role,
        content: m.content,
      }));

      while (true) {
        const response = await callClaude(
          this.plugin.settings.apiKey,
          this.plugin.settings.model,
          this.plugin.settings.maxTokens,
          apiMessages,
          TOOLS,
        );

        if (response.stop_reason === 'tool_use') {
          // Add assistant message with tool_use blocks
          const assistantContent = response.content;
          apiMessages.push({ role: 'assistant', content: assistantContent });

          // Execute tools and collect results
          const toolResults = [];
          for (const block of assistantContent) {
            if (block.type === 'tool_use') {
              const result = await executeTool(this.app, block.name, block.input);
              toolResults.push({
                type: 'tool_result',
                tool_use_id: block.id,
                content: result,
              });
            }
          }

          // Add tool results message
          apiMessages.push({ role: 'user', content: toolResults });

          // Show intermediate state
          this.messages.push({ role: 'assistant', content: assistantContent });
          this.messages.push({ role: 'user', content: toolResults });

        } else {
          // end_turn: final response
          const finalText = response.content
            .filter(b => b.type === 'text')
            .map(b => b.text)
            .join('');
          this.messages.push({ role: 'assistant', content: finalText });
          break;
        }
      }
    } catch (e) {
      this.messages.push({ role: 'assistant', content: `❌ 오류: ${e.message}` });
    }

    this.isLoading = false;
    this.render();
  }
}

// ──────────────────────────────────────────────
// Settings Tab
// ──────────────────────────────────────────────
class ClaudeSettingTab extends PluginSettingTab {
  constructor(app, plugin) {
    super(app, plugin);
    this.plugin = plugin;
  }

  display() {
    const { containerEl } = this;
    containerEl.empty();
    containerEl.createEl('h2', { text: 'Claude File Manager 설정' });

    new Setting(containerEl)
      .setName('Anthropic API Key')
      .setDesc('https://console.anthropic.com 에서 발급받은 API 키')
      .addText(text => text
        .setPlaceholder('sk-ant-...')
        .setValue(this.plugin.settings.apiKey)
        .onChange(async v => {
          this.plugin.settings.apiKey = v.trim();
          await this.plugin.saveSettings();
        })
      );

    new Setting(containerEl)
      .setName('모델')
      .setDesc('사용할 Claude 모델')
      .addDropdown(drop => drop
        .addOption('claude-sonnet-4-6', 'Claude Sonnet 4.6 (추천)')
        .addOption('claude-haiku-4-5-20251001', 'Claude Haiku 4.5 (빠름/저렴)')
        .addOption('claude-opus-4-6', 'Claude Opus 4.6 (최고 성능)')
        .setValue(this.plugin.settings.model)
        .onChange(async v => {
          this.plugin.settings.model = v;
          await this.plugin.saveSettings();
        })
      );

    new Setting(containerEl)
      .setName('최대 토큰')
      .setDesc('응답 최대 길이 (기본: 4096)')
      .addText(text => text
        .setValue(String(this.plugin.settings.maxTokens))
        .onChange(async v => {
          const n = parseInt(v);
          if (!isNaN(n) && n > 0) {
            this.plugin.settings.maxTokens = n;
            await this.plugin.saveSettings();
          }
        })
      );
  }
}

// ──────────────────────────────────────────────
// Main Plugin
// ──────────────────────────────────────────────
class ClaudeManagerPlugin extends Plugin {
  async onload() {
    await this.loadSettings();

    this.registerView(VIEW_TYPE, leaf => new ClaudeView(leaf, this));

    this.addRibbonIcon('bot', 'Claude File Manager', () => this.activateView());

    this.addCommand({
      id: 'open-claude-manager',
      name: 'Claude Manager 열기',
      callback: () => this.activateView(),
    });

    this.addSettingTab(new ClaudeSettingTab(this.app, this));
  }

  onunload() {
    this.app.workspace.detachLeavesOfType(VIEW_TYPE);
  }

  async activateView() {
    const existing = this.app.workspace.getLeavesOfType(VIEW_TYPE);
    if (existing.length) {
      this.app.workspace.revealLeaf(existing[0]);
      return;
    }
    const leaf = this.app.workspace.getRightLeaf(false);
    await leaf.setViewState({ type: VIEW_TYPE, active: true });
    this.app.workspace.revealLeaf(leaf);
  }

  async loadSettings() {
    this.settings = Object.assign({}, DEFAULT_SETTINGS, await this.loadData());
  }

  async saveSettings() {
    await this.saveData(this.settings);
  }
}

module.exports = ClaudeManagerPlugin;
