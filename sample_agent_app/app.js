// Client-side JavaScript for Enterprise AI Chat Web App
document.addEventListener('DOMContentLoaded', () => {
    const chatViewport = document.getElementById('chatViewport');
    const chatMessages = document.getElementById('chatMessages');
    const chatInput = document.getElementById('chatInput');
    const sendBtn = document.getElementById('sendBtn');
    const outageToggle = document.getElementById('outageToggle');
    const clearChatBtn = document.getElementById('clearChatBtn');

    let conversationHistory = [];

    // Enable/Disable Send Button based on input
    chatInput.addEventListener('input', () => {
        chatInput.style.height = 'auto';
        chatInput.style.height = Math.min(chatInput.scrollHeight, 120) + 'px';
        sendBtn.disabled = chatInput.value.trim().length === 0;
    });

    // Enter Key Handler
    chatInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            if (!sendBtn.disabled) {
                sendMessage();
            }
        }
    });

    // Clear Chat
    clearChatBtn.addEventListener('click', () => {
        chatMessages.innerHTML = `
            <div class="message-row assistant-row">
                <div class="avatar assistant-avatar">🤖</div>
                <div class="message-content">
                    <div class="message-bubble">
                        Chat reset! Ask me simple questions or complex coding tasks to see live Model Router auto-routing between Gemini and Claude.
                    </div>
                    <div class="routing-badge badge-gemini">
                        ⚡ Auto-Routed to Gemini 3.6 Flash (Intent: GENERAL)
                    </div>
                </div>
            </div>
        `;
        conversationHistory = [];
    });

    // Send Message
    sendBtn.addEventListener('click', sendMessage);

    async function sendMessage() {
        const text = chatInput.value.trim();
        if (!text) return;

        // Reset Input
        chatInput.value = '';
        chatInput.style.height = 'auto';
        sendBtn.disabled = true;

        // Render User Message
        appendMessage('user', text);
        conversationHistory.push({ role: 'user', content: text });

        // Show Typing Indicator
        const loadingId = appendTypingIndicator();

        // Call FastAPI Google ADK Agent endpoint
        const simulate429 = outageToggle.checked;
        const apiEndpoint = '/api/chat';

        try {
            const payload = {
                messages: conversationHistory,
                simulate_429: simulate429
            };

            const response = await fetch(apiEndpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify(payload)
            });

            const data = await response.json();
            removeTypingIndicator(loadingId);

            if (response.ok && data.success) {
                const assistantText = data.content;
                const modelUsed = data.model || 'gemini-3.6-flash';
                const telemetry = data.telemetry || {};
                const usage = data.usage || {};

                // Update session counters
                sessionTurns++;
                sessionTokens += (usage.total_tokens || 0);
                sessionCost += (telemetry.cost_est_usd || 0);

                document.getElementById('statTurns').textContent = sessionTurns;
                document.getElementById('statTokens').textContent = sessionTokens.toLocaleString();
                document.getElementById('statCost').textContent = `$${sessionCost.toFixed(6)}`;
                if (telemetry.tenant_id) {
                    document.getElementById('statTenant').textContent = telemetry.tenant_id;
                }

                // Determine routing badge type
                let badgeClass = 'badge-gemini';
                let intent = telemetry.intent || 'GENERAL';
                let badgeText = `⚡ Auto-Routed to ${modelUsed} (Intent: ${intent})`;

                if (data.fallback_triggered || simulate429) {
                    badgeClass = 'badge-fallback';
                    badgeText = `🔥 Primary 429 Outage → Transparent Failover → Served by ${modelUsed}`;
                } else if (modelUsed.toLowerCase().includes('claude') || intent === 'CODE') {
                    badgeClass = 'badge-claude';
                    badgeText = `💜 Auto-Routed to ${modelUsed} (Complex Reasoning / Code)`;
                }

                appendMessage('assistant', assistantText, badgeClass, badgeText, data);
                conversationHistory.push({ role: 'assistant', content: assistantText });
            } else {
                appendMessage('assistant', `⚠️ Agent Error: ${data.detail || 'Server Error'}`, 'badge-fallback', 'Error Response');
            }
        } catch (err) {
            removeTypingIndicator(loadingId);
            appendMessage('assistant', `⚠️ Network Error: Unable to reach Model Router Gateway.`, 'badge-fallback', 'Connection Failed');
        }
    }

    let sessionTurns = 0;
    let sessionTokens = 0;
    let sessionCost = 0.0;

    function appendMessage(role, text, badgeClass = '', badgeText = '', rawData = null) {
        const row = document.createElement('div');
        row.className = `message-row ${role}-row`;

        const avatar = document.createElement('div');
        avatar.className = `avatar ${role}-avatar`;
        avatar.textContent = role === 'user' ? '👤' : '🤖';

        const content = document.createElement('div');
        content.className = 'message-content';

        const bubble = document.createElement('div');
        bubble.className = 'message-bubble';
        bubble.textContent = text;

        content.appendChild(bubble);

        if (role === 'assistant' && badgeText) {
            const badge = document.createElement('div');
            badge.className = `routing-badge ${badgeClass}`;
            badge.textContent = badgeText;
            content.appendChild(badge);

            // Render Per-Request Observability & FinOps Telemetry Card
            if (rawData && rawData.telemetry) {
                const telemetry = rawData.telemetry;
                const usage = rawData.usage || {};
                const latency = rawData.latency_ms || 0;
                const cost = (telemetry.cost_est_usd || 0).toFixed(6);

                const card = document.createElement('div');
                card.className = 'telemetry-card';
                card.innerHTML = `
                    <div class="telemetry-header">
                        <span class="telemetry-title">📊 Real-Time Observability & FinOps Telemetry</span>
                        <span class="telemetry-bq-tag">⚡ BigQuery Logged</span>
                    </div>
                    <div class="telemetry-grid">
                        <div class="telemetry-metric">
                            <span class="metric-label">Target Model</span>
                            <span class="metric-value model-val">${rawData.model}</span>
                            <span class="metric-sub">Intent: ${telemetry.intent || 'GENERAL'}</span>
                        </div>
                        <div class="telemetry-metric">
                            <span class="metric-label">Token Breakdown</span>
                            <span class="metric-value token-val">${usage.total_tokens || 0} tokens</span>
                            <span class="metric-sub">In: ${usage.prompt_tokens || 0} · Out: ${usage.completion_tokens || 0}</span>
                        </div>
                        <div class="telemetry-metric">
                            <span class="metric-label">Latency & Cost</span>
                            <span class="metric-value latency-val">${latency} ms</span>
                            <span class="metric-sub">Est. Cost: $${cost}</span>
                        </div>
                        <div class="telemetry-metric">
                            <span class="metric-label">Tenant Governance</span>
                            <span class="metric-value tenant-val">${telemetry.tenant_id || 'dev-team'}</span>
                            <span class="metric-sub" title="${telemetry.identity}">${(telemetry.identity || 'user').split('@')[0]}</span>
                        </div>
                    </div>
                    <details class="telemetry-json-details">
                        <summary>🔍 Inspect Raw Gateway Telemetry Payload</summary>
                        <pre class="telemetry-json-code">${JSON.stringify(rawData, null, 2)}</pre>
                    </details>
                `;
                content.appendChild(card);
            }
        }

        row.appendChild(avatar);
        row.appendChild(content);

        chatMessages.appendChild(row);
        chatViewport.scrollTop = chatViewport.scrollHeight;
    }

    function appendTypingIndicator() {
        const id = 'typing-' + Date.now();
        const row = document.createElement('div');
        row.className = 'message-row assistant-row';
        row.id = id;

        row.innerHTML = `
            <div class="avatar assistant-avatar">🤖</div>
            <div class="message-content">
                <div class="message-bubble" style="color: var(--text-secondary);">
                    Model Router analyzing intent & selecting model...
                </div>
            </div>
        `;

        chatMessages.appendChild(row);
        chatViewport.scrollTop = chatViewport.scrollHeight;
        return id;
    }

    function removeTypingIndicator(id) {
        const el = document.getElementById(id);
        if (el) el.remove();
    }
});
