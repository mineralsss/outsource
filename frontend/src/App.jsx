import { useState, useRef, useEffect, Children, isValidElement, cloneElement } from 'react';
import ReactMarkdown from 'react-markdown';
import './App.css';
import AdminPage from './AdminPage';
import batmanThinkingGif from './assets/batman-thinking.gif';
import { apiFetch } from './lib/api';

const SITE_PASSWORD = import.meta.env.VITE_SITE_PASSWORD;
const SHOW_DEBUG = import.meta.env.DEV || import.meta.env.VITE_SHOW_DEBUG === 'true';

// ─── Highlighted Source Component ─────────────────────────────────────────────

const STOP_WORDS = new Set([
  'the','a','an','is','are','was','were','be','been','being','have','has','had',
  'do','does','did','will','would','shall','should','may','might','must','can',
  'could','to','of','in','for','on','with','at','by','from','as','into','about',
  'between','through','during','before','after','above','below','up','down',
  'out','off','over','under','again','further','then','once','here','there',
  'when','where','why','how','all','each','every','both','few','more','most',
  'other','some','such','no','nor','not','only','own','same','so','than','too',
  'very','just','because','but','and','or','if','that','this','it','its','they',
  'their','them','these','those','what','which','who','whom','your','you','we',
  'our','my','me','he','she','his','her','i','also','use','using','please',
  'make','sure','check','need','get','go','see','like','know','want','take',
  // Vietnamese stop words
  'của','và','trong','cho','các','với','không','có','được','những','là','như','từ',
  'một','đến','để','về','tại','này','khi','bởi','nên','nếu','thì','đã','sẽ','đang',
  'bạn','vui','lòng','liên','hệ','người','dùng','mới','rất','nhiều','hay','hoặc'
]);

function HighlightedSource({ content, answerText }) {
  if (!answerText || !content) return content;

  const renderMandatoryHighlights = (text, keyPrefix) => {
    const parts = text.split(/(bắt buộc)/gi);
    return parts.map((piece, idx) => {
      if (/^bắt buộc$/i.test(piece)) {
        return (
          <mark key={`${keyPrefix}-mandatory-${idx}`} className="mandatory-highlight">
            {piece}
          </mark>
        );
      }
      return piece;
    });
  };

  // Extract meaningful keywords from the answer (>= 3 chars, not stop words, support Vietnamese accents)
  const answerKeywords = new Set(
    answerText.toLowerCase()
      .replace(/[^a-z0-9àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ\s]/g, ' ')
      .split(/\s+/)
      .filter(w => w.length >= 3 && !STOP_WORDS.has(w))
  );

  if (answerKeywords.size === 0) return content;

  // Split content into sentences/clauses. We keep the delimiters so we can rebuild exactly.
  // Regex matches characters up to a punctuation mark + space/newline, OR end of string.
  const sentenceRegex = /([^.?!:\n]+[.?!:\n]+|[^.?!:\n]+$)/g;
  const parts = content.match(sentenceRegex) || [content];

  return parts.map((part, i) => {
    // Count how many answerKeywords are in this sentence
    const partWords = part.toLowerCase()
      .replace(/[^a-z0-9àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ\s]/g, ' ')
      .split(/\s+/);
      
    let matchCount = 0;
    for (const pw of partWords) {
      if (answerKeywords.has(pw)) matchCount++;
    }

    // Require at least 2 strong keyword matches to highlight a sentence
    // For longer sentences, scale it slightly up to 3 max.
    const threshold = Math.min(3, Math.max(2, Math.floor(partWords.length * 0.15)));
    
    if (matchCount >= threshold) {
      return (
        <mark key={i} className="source-highlight">
          {renderMandatoryHighlights(part, `hl-${i}`)}
        </mark>
      );
    }
    return <span key={i}>{renderMandatoryHighlights(part, `plain-${i}`)}</span>;
  });
}

// Generate or retrieve a persistent user ID
function getUserId() {
  let userId = localStorage.getItem('it_support_user_id');
  if (!userId) {
    userId = 'user-' + crypto.randomUUID();
    localStorage.setItem('it_support_user_id', userId);
  }
  return userId;
}

// Generate a new thread ID for each chat session
function newThreadId() {
  return 'thread-' + crypto.randomUUID();
}

const GREETING =
  "Dạ shop chào mình ạ. Mình cần xem sản phẩm gì, ví dụ nồi cơm, máy xay hay máy hút bụi, để em lọc mẫu phù hợp giúp mình nhé?";

function formatPrice(value) {
  const number = Number(value || 0);
  if (!Number.isFinite(number) || number <= 0) return '';
  return `${number.toLocaleString('vi-VN')}đ`;
}

function imageDebugText(debug) {
  const imageSearch = debug?.imageSearch;
  if (!imageSearch) return '';
  const parts = [
    `method=${imageSearch.method || 'n/a'}`,
    `requested=${imageSearch.requestedMethod || 'n/a'}`,
    `vision=${imageSearch.visionEnabled ? 'on' : 'off'}`,
    `product=${imageSearch.productId || 'none'}`,
    `score=${typeof imageSearch.score === 'number' ? imageSearch.score : 'n/a'}`,
  ];
  if (imageSearch.visionError) {
    parts.push(`error=${imageSearch.visionError}`);
  }
  if (imageSearch.categorySuggestions) {
    parts.push(`suggestions=${imageSearch.categoryQuery || 'category'}`);
  }
  if (imageSearch.ambiguityNote && !imageSearch.categorySuggestions) {
    parts.push(`note=${imageSearch.ambiguityNote}`);
  }
  return parts.join(' · ');
}

function buildConversationHistory(messages) {
  return messages
    .filter((message) => !message.isLoading && !message.isStreaming && message.text)
    .slice(-8)
    .map((message) => ({
      role: message.sender === 'user' ? 'customer' : 'assistant',
      content: message.text,
    }));
}

// ─── Thread Storage (localStorage) ────────────────────────────────────────────

function loadThreads() {
  try {
    const raw = localStorage.getItem('it_support_threads');
    return raw ? JSON.parse(raw) : [];
  } catch {
    return [];
  }
}

function saveThreads(threads) {
  localStorage.setItem('it_support_threads', JSON.stringify(threads));
}

function upsertThread(threadId, title) {
  const threads = loadThreads();
  const existing = threads.find(t => t.id === threadId);
  if (existing) {
    existing.title = title || existing.title;
    existing.updatedAt = Date.now();
  } else {
    threads.unshift({ id: threadId, title: title || 'New Chat', createdAt: Date.now(), updatedAt: Date.now() });
  }
  saveThreads(threads);
  return loadThreads();
}

function deleteThread(threadId) {
  const threads = loadThreads().filter(t => t.id !== threadId);
  saveThreads(threads);
  localStorage.removeItem(`it_thread_msgs_${threadId}`);
  return threads;
}

function saveThreadMessages(threadId, messages) {
  // Only save non-loading, non-streaming messages
  const toSave = messages.filter(m => !m.isLoading && !m.isStreaming);
  localStorage.setItem(`it_thread_msgs_${threadId}`, JSON.stringify(toSave));
}

function loadThreadMessages(threadId) {
  try {
    const raw = localStorage.getItem(`it_thread_msgs_${threadId}`);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function stripInlineCitationMarkers(text) {
  const markerRegex = /\n\s*Citations\s*:\s*\n/i;
  const match = text.match(markerRegex);
  if (!match || match.index === undefined) {
    return (text || "").replace(/\s*\[\d+\]/g, "").replace(/[ \t]{2,}/g, " ");
  }

  const body = text
    .slice(0, match.index)
    .replace(/\s*\[\d+\]/g, "")
    .replace(/[ \t]{2,}/g, " ")
    .trimEnd();
  const citations = text.slice(match.index).trim();
  return `${body}\n\n${citations}`.trim();
}

function renderMandatoryParts(text, keyPrefix) {
  if (typeof text !== 'string') return text;
  const parts = text.split(/(bắt buộc)/gi);
  return parts.map((piece, idx) => {
    if (/^bắt buộc$/i.test(piece)) {
      return (
        <span key={`${keyPrefix}-mandatory-${idx}`} className="mandatory-highlight">
          {piece}
        </span>
      );
    }
    return piece;
  });
}

function renderMandatoryInChildren(children, keyPrefix = 'mandatory') {
  return Children.map(children, (child, idx) => {
    const childKey = `${keyPrefix}-${idx}`;

    if (typeof child === 'string') {
      return renderMandatoryParts(child, childKey);
    }

    if (Array.isArray(child)) {
      return renderMandatoryInChildren(child, childKey);
    }

    if (isValidElement(child) && child.props?.children) {
      return cloneElement(child, {
        ...child.props,
        children: renderMandatoryInChildren(child.props.children, childKey),
      });
    }

    return child;
  });
}

// ─── App Component ────────────────────────────────────────────────────────────

function App() {
  const [isUnlocked, setIsUnlocked] = useState(() => {
    if (!SITE_PASSWORD) return true;
    return sessionStorage.getItem('site_unlocked') === 'true';
  });
  const [passwordInput, setPasswordInput] = useState('');
  const [passwordError, setPasswordError] = useState('');
  const [currentPage, setCurrentPage] = useState(window.location.pathname === '/admin' ? 'admin' : 'chat');

  useEffect(() => {
    const handlePopState = () => {
      setCurrentPage(window.location.pathname === '/admin' ? 'admin' : 'chat');
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  const navigateTo = (path) => {
    window.history.pushState({}, '', path);
    setCurrentPage(path === '/admin' ? 'admin' : 'chat');
  };
  const [messages, setMessages] = useState([
    { id: -1, text: "", sender: 'bot', sources: [], isLoading: true }
  ]);
  const [input, setInput] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [modelReady, setModelReady] = useState(false);
  const [imagePreview, setImagePreview] = useState(null);
  const [attachedImage, setAttachedImage] = useState(null);
  const messagesEndRef = useRef(null);
  const fileInputRef = useRef(null);

  // Sidebar
  const [threads, setThreads] = useState(() => loadThreads());

  // Persistent user ID + per-session thread ID
  const [userId] = useState(() => getUserId());
  const [threadId, setThreadId] = useState(() => newThreadId());

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  };

  useEffect(() => {
    scrollToBottom();
  }, [messages]);

  useEffect(() => {
    if (!imagePreview) return;

    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        setImagePreview(null);
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [imagePreview]);

  // Auto-save messages to localStorage when they change
  useEffect(() => {
    // Only save if there's actual user conversation (not just the greeting)
    const hasUserMessages = messages.some(m => m.sender === 'user');
    if (hasUserMessages && modelReady) {
      saveThreadMessages(threadId, messages);
    }
  }, [messages, threadId, modelReady]);

  // Load greeting after initial delay to simulate model initialization
  useEffect(() => {
    const timer = setTimeout(() => {
      setMessages([
        { id: 1, text: GREETING, sender: 'bot', sources: [], products: [] }
      ]);
      setModelReady(true);
    }, 500);

    return () => clearTimeout(timer);
  }, []);

  const handleNewChat = () => {
    const newId = newThreadId();
    setThreadId(newId);
    setMessages([
      { id: 1, text: GREETING, sender: 'bot', sources: [], products: [] }
    ]);
  };

  // Load a past thread from localStorage
  const handleLoadThread = (tid) => {
    setThreadId(tid);
    const saved = loadThreadMessages(tid);
    if (saved && saved.length > 0) {
      setMessages(saved);
    } else {
      setMessages([
        { id: 1, text: GREETING, sender: 'bot', sources: [], products: [] }
      ]);
    }
  };

  const handleDeleteThread = (e, tid) => {
    e.stopPropagation();
    const updated = deleteThread(tid);
    setThreads(updated);
    // If deleting the active thread, start a new chat
    if (tid === threadId) {
      handleNewChat();
    }
  };

  const handleImageSelected = (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (!file.type.startsWith('image/')) {
      event.target.value = '';
      return;
    }
    if (attachedImage?.url) {
      URL.revokeObjectURL(attachedImage.url);
    }
    setAttachedImage({
      file,
      url: URL.createObjectURL(file),
      name: file.name,
    });
  };

  const clearAttachedImage = () => {
    if (attachedImage?.url) {
      URL.revokeObjectURL(attachedImage.url);
    }
    setAttachedImage(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handleSend = async () => {
    const query = input.trim();
    const imageAttachment = attachedImage;
    if (!query && !imageAttachment) return;

    const conversationHistory = buildConversationHistory(messages);

    // Save/update thread in sidebar list (use first user message as title)
    const isFirstMessage = messages.filter(m => m.sender === 'user').length === 0;
    const titleBase = query || imageAttachment?.name || 'Image message';
    const title = isFirstMessage ? titleBase.slice(0, 50) + (titleBase.length > 50 ? '…' : '') : undefined;
    setThreads(upsertThread(threadId, title));

    // Add user message
    const userMessage = {
      id: Date.now(),
      text: query,
      sender: 'user',
      sources: [],
      imageUrl: imageAttachment?.url || null,
      imageName: imageAttachment?.name || '',
    };
    setMessages(prev => [...prev, userMessage]);
    setInput("");
    setAttachedImage(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
    setIsLoading(true);

    // Add a bot message that we'll stream into
    const botId = Date.now() + 1;
    setMessages(prev => [...prev, {
      id: botId,
      text: "",
      sender: 'bot',
      sources: [],
      isStreaming: true,
      statusText: imageAttachment ? "Identifying image..." : "Thinking..."
    }]);

    try {
      const commonPayload = {
        conversationId: threadId,
        customer: {
          id: userId,
          name: "Website customer",
        },
        channel: "website",
        conversationHistory,
        businessRules: {
          allowCreateOrder: false,
          allowDiscountPromise: false,
          handoffWhenPhoneDetected: true,
          handoffWhenLowConfidence: true,
          minConfidence: 0.65,
        },
      };

      const response = imageAttachment
        ? await (() => {
            const formData = new FormData();
            formData.append('conversationId', commonPayload.conversationId);
            formData.append('customer', JSON.stringify(commonPayload.customer));
            formData.append('channel', commonPayload.channel);
            formData.append('text', query);
            formData.append('conversationHistory', JSON.stringify(commonPayload.conversationHistory));
            formData.append('businessRules', JSON.stringify(commonPayload.businessRules));
            formData.append('image', imageAttachment.file, imageAttachment.name);
            return apiFetch('/v1/chat/image', {
              method: "POST",
              body: formData,
            });
          })()
        : await apiFetch('/v1/chat', {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              ...commonPayload,
              message: {
                id: `msg-${Date.now()}`,
                text: query,
                type: "text",
                timestamp: new Date().toISOString(),
              },
            })
          });

      let payload = null;
      try {
        payload = await response.json();
      } catch {
        payload = null;
      }

      if (!response.ok) {
        if (response.status === 404 && imageAttachment) {
          throw new Error("Image chat endpoint was not found. Restart the backend so /v1/chat/image is loaded.");
        }
        throw new Error(payload?.error?.message || payload?.detail || "Failed to fetch response.");
      }

      if (!payload?.success) {
        throw new Error(payload?.error?.message || "Backend returned an unsuccessful response.");
      }

      const data = payload.data || {};
      const products = Array.isArray(data.retrievedProducts) ? data.retrievedProducts : [];
      setMessages(prev =>
        prev.map(msg =>
          msg.id === botId
            ? {
                ...msg,
                text: data.reply || "Dạ em chưa có phản hồi phù hợp.",
                products,
                confidence: data.confidence,
                handoff: data.handoff,
                handoffReason: data.handoffReason,
                debug: data.debug,
                sources: [],
                sourcesExpanded: false,
                is_from_rag: products.length > 0,
                isStreaming: false,
                statusText: ""
              }
            : msg
        )
      );

      // Update thread timestamp
      setThreads(upsertThread(threadId));
    } catch (error) {
      console.error("Error:", error);
      setMessages(prev =>
        prev.map(msg =>
          msg.id === botId
            ? { id: botId, text: `Error: ${error.message}`, sender: 'system-error', sources: [], isStreaming: false }
            : msg
        )
      );
    } finally {
      setIsLoading(false);
    }
  };

  const setMessageFeedback = (messageId, value) => {
    setMessages(prev =>
      prev.map(m => {
        if (m.id !== messageId) return m;
        const next = m.feedback === value ? null : value;
        return { ...m, feedback: next };
      })
    );
  };

  const toggleMessageSources = (messageId) => {
    setMessages(prev =>
      prev.map(m =>
        m.id === messageId
          ? { ...m, sourcesExpanded: !m.sourcesExpanded }
          : m
      )
    );
  };

  const handleKeyPress = (e) => {
    if (e.key === 'Enter') {
      handleSend();
    }
  };

  const formatTime = (timestamp) => {
    const d = new Date(timestamp);
    const now = new Date();
    const diffMs = now - d;
    const diffMins = Math.floor(diffMs / 60000);
    const diffHours = Math.floor(diffMs / 3600000);
    const diffDays = Math.floor(diffMs / 86400000);

    if (diffMins < 1) return 'Just now';
    if (diffMins < 60) return `${diffMins}m ago`;
    if (diffHours < 24) return `${diffHours}h ago`;
    if (diffDays < 7) return `${diffDays}d ago`;
    return d.toLocaleDateString();
  };

  const handleUnlock = (event) => {
    event.preventDefault();
    if (!SITE_PASSWORD) {
      setIsUnlocked(true);
      return;
    }

    if (passwordInput === SITE_PASSWORD) {
      sessionStorage.setItem('site_unlocked', 'true');
      setPasswordError('');
      setIsUnlocked(true);
      return;
    }

    setPasswordError('Incorrect password.');
  };

  if (!isUnlocked) {
    return (
      <div className="site-lock-screen">
        <form className="site-lock-card" onSubmit={handleUnlock}>
          <h1>Protected Site</h1>
          <p>Enter password to continue.</p>
          <input
            type="password"
            className="site-lock-input"
            value={passwordInput}
            onChange={(event) => {
              setPasswordInput(event.target.value);
              if (passwordError) setPasswordError('');
            }}
            placeholder="Password"
            autoFocus
          />
          {passwordError ? <div className="site-lock-error">{passwordError}</div> : null}
          <button type="submit" className="site-lock-button">Unlock</button>
        </form>
      </div>
    );
  }

  return (
    <>
      {currentPage === 'chat' ? (
        <div className="app-layout">
          {/* Chat history sidebar — always visible */}
          <aside className="chat-sidebar">
            <div className="sidebar-header">
              <h2>Chat History</h2>
            </div>
            <button className="sidebar-new-chat-btn" onClick={handleNewChat}>
              + New Chat
            </button>
            <div className="sidebar-thread-list">
              {threads.length === 0 ? (
                <div className="sidebar-empty">No past conversations</div>
              ) : (
                threads
                  .sort((a, b) => b.updatedAt - a.updatedAt)
                  .map(t => (
                    <div
                      key={t.id}
                      className={`sidebar-thread-item ${t.id === threadId ? 'active' : ''}`}
                      onClick={() => handleLoadThread(t.id)}
                    >
                      <div className="thread-info">
                        <span className="thread-title">{t.title}</span>
                        <span className="thread-time">{formatTime(t.updatedAt)}</span>
                      </div>
                      <button
                        className="thread-delete-btn"
                        onClick={(e) => handleDeleteThread(e, t.id)}
                        title="Delete conversation"
                      >
                        🗑
                      </button>
                    </div>
                  ))
              )}
            </div>
          </aside>

          {/* Main chat container */}
          <div className="chatbot-container">
            <header className="chatbot-header">
              <div className="header-content">
                <div>
                  <h1>SalesBot</h1>
                  <p>Product sales assistant</p>
                </div>
                <div className="header-actions">
                  <button className="admin-link" onClick={() => navigateTo('/admin')}>⚙️ Admin</button>
                </div>
              </div>
            </header>

            <main className="chat-history">
              {messages.map((msg) => (
                <div key={msg.id} className={`message ${msg.sender}`}>
                  {(() => {
                    const displayMarkdown = stripInlineCitationMarkers(msg.text || "");
                    const imageDebug = SHOW_DEBUG ? imageDebugText(msg.debug) : "";
                    return (
                  <div className={`message-bubble ${(msg.isLoading || (msg.isStreaming && !msg.text)) ? 'loading' : ''}`}>
                    {(msg.isLoading || (msg.isStreaming && !msg.text)) ? (
                      <div className="in-bubble-thinking">
                        <img
                          className="thinking-gif"
                          src={batmanThinkingGif}
                          alt={msg.statusText || 'Thinking...'}
                        />
                        <span className="thinking-label">{msg.statusText || 'Thinking...'}</span>
                      </div>
                    ) : (
                      <>
                        {msg.imageUrl && (
                          <button
                            type="button"
                            className="message-image-button"
                            onClick={() => setImagePreview({ src: msg.imageUrl, alt: msg.imageName || 'Attached image' })}
                          >
                            <img src={msg.imageUrl} alt={msg.imageName || 'Attached image'} />
                          </button>
                        )}
                        <div className="markdown-body">
                          <ReactMarkdown
                            components={{
                              p: ({ children }) => <p>{renderMandatoryInChildren(children, 'p')}</p>,
                              li: ({ children }) => <li>{renderMandatoryInChildren(children, 'li')}</li>,
                              td: ({ children }) => <td>{renderMandatoryInChildren(children, 'td')}</td>,
                              th: ({ children }) => <th>{renderMandatoryInChildren(children, 'th')}</th>,
                              strong: ({ children }) => <strong>{renderMandatoryInChildren(children, 'strong')}</strong>,
                              img: ({ src, alt }) => {
                                if (!src) return null;
                                const label = alt || 'Image';
                                return (
                                  <span className="markdown-image-wrap">
                                    <img src={src} alt={label} loading="lazy" />
                                    <button
                                      type="button"
                                      className="markdown-image-expand-btn"
                                      aria-label="View image full size"
                                      title="View full size"
                                      onClick={() => setImagePreview({ src, alt: label })}
                                    >
                                      🔍
                                    </button>
                                  </span>
                                );
                              },
                            }}
                          >
                            {displayMarkdown}
                          </ReactMarkdown>
                        </div>
                        {msg.products && msg.products.length > 0 && (
                          <div className="product-results">
                            {msg.products.map((product) => (
                              <article key={product.productCode} className="product-card">
                                {product.imageUrl && (
                                  <button
                                    type="button"
                                    className="product-image-button"
                                    onClick={() => setImagePreview({ src: product.imageUrl, alt: product.name })}
                                  >
                                    <img src={product.imageUrl} alt={product.name} loading="lazy" />
                                  </button>
                                )}
                                <div className="product-card-body">
                                  <div className="product-code">{product.productCode}</div>
                                  <h3>{product.name}</h3>
                                  <div className="product-meta">
                                    {formatPrice(product.finalPrice || product.price) && (
                                      <span className="product-price">
                                        {formatPrice(product.finalPrice || product.price)}
                                      </span>
                                    )}
                                    {product.status && <span className="product-status">{product.status}</span>}
                                  </div>
                                  {product.productUrl && (
                                    <a href={product.productUrl} target="_blank" rel="noreferrer">
                                      View product
                                    </a>
                                  )}
                                </div>
                              </article>
                            ))}
                          </div>
                        )}
                        {msg.sender === 'bot' && !msg.isStreaming && imageDebug && (
                          <div className="image-debug-strip">
                            {imageDebug}
                          </div>
                        )}
                        {msg.sender === 'bot' && !msg.isStreaming && (
                          <div className="feedback-row">
                            <button
                              type="button"
                              className={`feedback-btn ${msg.feedback === 'up' ? 'active' : ''}`}
                              onClick={() => setMessageFeedback(msg.id, 'up')}
                              aria-label="Thumbs up"
                              title="Helpful"
                            >
                              👍
                            </button>
                            <button
                              type="button"
                              className={`feedback-btn ${msg.feedback === 'down' ? 'active' : ''}`}
                              onClick={() => setMessageFeedback(msg.id, 'down')}
                              aria-label="Thumbs down"
                              title="Not helpful"
                            >
                              👎
                            </button>
                          </div>
                        )}
                        {msg.is_from_rag && msg.sources && msg.sources.length > 0 && !msg.isStreaming && (
                          <div className="sources-container">
                            <div className="sources-header-row">
                              <div className="sources-label">📚 Sources:</div>
                              <button
                                type="button"
                                className="sources-toggle-btn"
                                onClick={() => toggleMessageSources(msg.id)}
                              >
                                {msg.sourcesExpanded ? 'Hide Sources' : 'Show Sources'}
                              </button>
                            </div>
                            {msg.sourcesExpanded && msg.sources.map((source, idx) => (
                              <div
                                key={idx}
                                className="source-item clickable"
                                onClick={() => {
                                  setMessages(prev =>
                                    prev.map(m =>
                                      m.id === msg.id
                                        ? {
                                            ...m,
                                            sources: (m.sources || []).map((s, si) =>
                                              si === idx ? { ...s, expanded: !s.expanded } : s
                                            ),
                                          }
                                        : m
                                    )
                                  );
                                }}
                              >
                                <div className="source-header">
                                  <span className="source-id">{source.source}</span>
                                  <span className="source-toggle">{source.expanded ? '▼' : '▶'}</span>
                                </div>
                                {source.expanded && (
                                  <div className="source-content">
                                    {(source.content || '').split(/\r?\n/).map((line, lineIdx) => {
                                      return (
                                        <div
                                          key={lineIdx}
                                          className="source-line"
                                        >
                                          <HighlightedSource content={line || ' '} answerText={msg.text} />
                                        </div>
                                      );
                                    })}
                                  </div>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </>
                    )}
                  </div>
                    );
                  })()}
                </div>
              ))}
              <div ref={messagesEndRef} />
            </main>

            {imagePreview && (
              <div
                className="image-lightbox-backdrop"
                onClick={() => setImagePreview(null)}
              >
                <div className="image-lightbox-dialog" onClick={(event) => event.stopPropagation()}>
                  <button
                    type="button"
                    className="image-lightbox-close"
                    onClick={() => setImagePreview(null)}
                  >
                    Close
                  </button>
                  <img
                    className="image-lightbox-image"
                    src={imagePreview.src}
                    alt={imagePreview.alt || 'Image preview'}
                  />
                </div>
              </div>
            )}

            <footer className="chat-input-area">
              {attachedImage && (
                <div className="attached-image-preview">
                  <button
                    type="button"
                    className="attached-image-thumb"
                    onClick={() => setImagePreview({ src: attachedImage.url, alt: attachedImage.name })}
                  >
                    <img src={attachedImage.url} alt={attachedImage.name} />
                  </button>
                  <span className="attached-image-name">{attachedImage.name}</span>
                  <button type="button" className="attached-image-remove" onClick={clearAttachedImage}>
                    Remove
                  </button>
                </div>
              )}
              <div className="chat-input-row">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/png,image/jpeg,image/webp,image/gif"
                  className="chat-image-input"
                  onChange={handleImageSelected}
                  disabled={isLoading || !modelReady}
                />
                <button
                  type="button"
                  className="attach-button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={isLoading || !modelReady}
                  title="Attach product image"
                  aria-label="Attach product image"
                >
                  📎
                </button>
                <input
                  type="text"
                  className="chat-input"
                  placeholder={modelReady ? "Ask about a product or attach an image..." : "Connecting..."}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyPress={handleKeyPress}
                  disabled={isLoading || !modelReady}
                  autoFocus
                />
                <button
                  className="send-button"
                  onClick={handleSend}
                  disabled={isLoading || !modelReady || (!input.trim() && !attachedImage)}
                >
                  {!modelReady ? "Loading..." : isLoading ? "Thinking..." : "Send"}
                </button>
              </div>
            </footer>
          </div>
        </div>
      ) : (
        <AdminPage onBack={() => navigateTo('/')} />
      )}
    </>
  );
}

export default App;
