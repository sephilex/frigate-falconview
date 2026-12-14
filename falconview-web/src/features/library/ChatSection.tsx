/** GenAI Assistant section (`/library/chat`) with tool execution and unconfigured fallback. */
import { Bot, RotateCcw, Send, Sparkles, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { LoadingState } from "@/components/LoadingState";
import { extractApiError, getApiErrorStatus } from "@/features/review/api";
import type { ExtendedShellConfig } from "@/features/review/types";
import {
  executeChatTool,
  extractEventIdsFromText,
  fetchGenAIModels,
  isChatConfigured,
  sendChatCompletion,
} from "./api";
import type { ChatUiMessage, ChatWireMessage } from "./types";
import styles from "./Library.module.css";

function messageText(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .map((part) => {
        if (typeof part === "string") return part;
        if (part && typeof part === "object" && "text" in part) {
          return String((part as { text?: unknown }).text ?? "");
        }
        return "";
      })
      .filter(Boolean)
      .join("\n");
  }
  return "";
}

export function ChatSection() {
  const { t } = useTranslation(["fv/events", "fv/common"]);
  const { config } = useAuth();
  const extConfig = config as ExtendedShellConfig | undefined;

  const [checkingConfig, setCheckingConfig] = useState(true);
  const [configured, setConfigured] = useState(false);

  const [uiMessages, setUiMessages] = useState<ChatUiMessage[]>([]);
  const [wireHistory, setWireHistory] = useState<ChatWireMessage[]>([]);
  const [inputValue, setInputValue] = useState("");
  const [generating, setGenerating] = useState(false);

  const abortRef = useRef<AbortController | null>(null);
  const transcriptEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    setCheckingConfig(true);
    fetchGenAIModels()
      .then((models) => {
        if (!cancelled) {
          setConfigured(isChatConfigured(extConfig, models));
        }
      })
      .catch(() => {
        if (!cancelled) {
          setConfigured(isChatConfigured(extConfig, null));
        }
      })
      .finally(() => {
        if (!cancelled) setCheckingConfig(false);
      });

    return () => {
      cancelled = true;
    };
  }, [extConfig]);

  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView?.({ behavior: "smooth" });
  }, [uiMessages, generating]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const suggestionsRaw = t("fv/events:library.chat.suggestions", {
    returnObjects: true,
  });
  const suggestions = Array.isArray(suggestionsRaw)
    ? suggestionsRaw.map((item) => String(item))
    : [];

  const handleReset = () => {
    abortRef.current?.abort();
    setGenerating(false);
    setUiMessages([]);
    setWireHistory([]);
  };

  const submitPrompt = async (promptText: string) => {
    const trimmed = promptText.trim();
    if (!trimmed || generating) return;

    const userMsgId = `user-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const userWire: ChatWireMessage = { role: "user", content: trimmed };
    const nextHistory = [...wireHistory, userWire];

    setUiMessages((prev) => [
      ...prev,
      { id: userMsgId, role: "user", content: trimmed },
    ]);
    setWireHistory(nextHistory);
    setInputValue("");
    setGenerating(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      let currentHistory = nextHistory;
      let response = await sendChatCompletion({
        messages: currentHistory,
        signal: controller.signal,
      });

      const toolsUsed = new Set<string>();
      const collectedEventIds = new Set<string>();

      for (const tc of response.tool_calls ?? []) {
        if (tc.name) toolsUsed.add(tc.name);
        if (tc.response) {
          for (const id of extractEventIdsFromText(tc.response)) {
            collectedEventIds.add(id);
          }
        }
      }

      // If the completion stopped requesting manual tool execution, execute via /chat/execute
      let guard = 0;
      while (
        response.finish_reason === "tool_calls" &&
        response.message?.tool_calls &&
        response.message.tool_calls.length > 0 &&
        guard < 4
      ) {
        guard += 1;
        const assistantToolRequest: ChatWireMessage = {
          role: "assistant",
          content: response.message.content ?? null,
          tool_calls: response.message.tool_calls,
        };
        const toolResults = await Promise.all(
          response.message.tool_calls.map(async (tc) => {
            const toolName = tc.function.name;
            toolsUsed.add(toolName);
            let parsedArgs: Record<string, unknown> = {};
            try {
              parsedArgs = JSON.parse(tc.function.arguments || "{}") as Record<
                string,
                unknown
              >;
            } catch {
              parsedArgs = {};
            }
            const result = await executeChatTool(toolName, parsedArgs);
            const serialized =
              typeof result === "string" ? result : JSON.stringify(result);
            for (const id of extractEventIdsFromText(serialized)) {
              collectedEventIds.add(id);
            }
            return {
              role: "tool" as const,
              tool_call_id: tc.id,
              name: toolName,
              content: serialized,
            };
          }),
        );
        currentHistory = [
          ...currentHistory,
          assistantToolRequest,
          ...toolResults,
        ];
        response = await sendChatCompletion({
          messages: currentHistory,
          signal: controller.signal,
        });
      }

      if (Array.isArray(response.messages) && response.messages.length > 0) {
        for (const m of response.messages) {
          if (m.role === "tool" && m.name) {
            toolsUsed.add(m.name);
            for (const id of extractEventIdsFromText(messageText(m.content))) {
              collectedEventIds.add(id);
            }
          }
        }
        setWireHistory(response.messages);
      } else if (response.message) {
        setWireHistory([...currentHistory, response.message]);
      }

      const finalContent =
        messageText(response.message?.content) ||
        t("fv/events:library.chat.errorFallback");
      for (const id of extractEventIdsFromText(finalContent)) {
        collectedEventIds.add(id);
      }

      setUiMessages((prev) => [
        ...prev,
        {
          id: `assistant-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          role: "assistant",
          content: finalContent,
          reasoning: response.message?.reasoning ?? response.reasoning,
          toolsUsed: [...toolsUsed],
          eventIds: [...collectedEventIds],
        },
      ]);
    } catch (err) {
      if ((err as { name?: string })?.name === "CanceledError") return;
      if ((err as { name?: string })?.name === "AbortError") return;

      const status = getApiErrorStatus(err);
      const errMsg = extractApiError(
        err,
        t("fv/events:library.chat.errorFallback"),
      );
      if (status === 400 && /not configured|chat|genai/i.test(errMsg)) {
        setConfigured(false);
        return;
      }

      setUiMessages((prev) => [
        ...prev,
        {
          id: `err-${Date.now()}`,
          role: "assistant",
          content: errMsg,
          error: true,
        },
      ]);
    } finally {
      setGenerating(false);
      abortRef.current = null;
    }
  };

  const handleFormSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void submitPrompt(inputValue);
  };

  return (
    <div className={styles.page}>
      <div className={styles.headerBar}>
        <h1 className={styles.sectionTitle}>
          {t("fv/common:sections.library.chat")}
        </h1>
        {configured && uiMessages.length > 0 ? (
          <button
            type="button"
            className={controls.button}
            onClick={handleReset}
          >
            <RotateCcw size={14} aria-hidden />
            <span>{t("fv/events:library.chat.newChat")}</span>
          </button>
        ) : null}
      </div>

      {checkingConfig ? (
        <LoadingState label={t("fv/common:loading")} />
      ) : !configured ? (
        <div className={styles.emptyState}>
          <Bot size={32} aria-hidden />
          <p className={styles.emptyTitle}>
            {t("fv/events:library.chat.disabledTitle")}
          </p>
          <p className={styles.emptyBody}>
            {t("fv/events:library.chat.disabledBody")}
          </p>
          <Link
            to="/settings/ai"
            className={`${controls.button} ${controls.primary}`}
          >
            <Sparkles size={15} aria-hidden />
            <span>{t("fv/events:library.chat.openAiSettings")}</span>
          </Link>
        </div>
      ) : (
        <div className={styles.chatShell}>
          <div className={styles.chatTranscript}>
            {uiMessages.length === 0 ? (
              <div className={styles.emptyState}>
                <Bot size={28} aria-hidden />
                <p className={styles.emptyTitle}>
                  {t("fv/events:library.chat.emptyTitle")}
                </p>
                <p className={styles.emptyBody}>
                  {t("fv/events:library.chat.emptyBody")}
                </p>
                <div className={styles.suggestionGrid}>
                  {suggestions.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      className={controls.button}
                      onClick={() => void submitPrompt(prompt)}
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              uiMessages.map((msg) => (
                <div
                  key={msg.id}
                  className={`${styles.chatBubble} ${
                    msg.role === "user" ? styles.chatUser : styles.chatAssistant
                  } ${msg.error ? styles.chatError : ""}`}
                >
                  {msg.toolsUsed && msg.toolsUsed.length > 0 ? (
                    <div className={styles.chatToolsRow}>
                      {msg.toolsUsed.map((toolName) => (
                        <span
                          key={toolName}
                          className={`${styles.pill} ${styles.pillAccent}`}
                        >
                          {t("fv/events:library.chat.toolUsed", {
                            name: toolName,
                          })}
                        </span>
                      ))}
                    </div>
                  ) : null}

                  <div>{msg.content}</div>

                  {msg.eventIds && msg.eventIds.length > 0 ? (
                    <div className={styles.chatEventsRow}>
                      <span>{t("fv/events:library.chat.relatedEvents")}:</span>
                      {msg.eventIds.slice(0, 6).map((eventId) => (
                        <Link
                          key={eventId}
                          to={`/search?event=${encodeURIComponent(eventId)}`}
                          className={controls.button}
                        >
                          {eventId}
                        </Link>
                      ))}
                    </div>
                  ) : null}
                </div>
              ))
            )}

            {generating ? (
              <div className={`${styles.chatBubble} ${styles.chatAssistant}`}>
                {t("fv/events:library.chat.thinking")}
              </div>
            ) : null}
            <div ref={transcriptEndRef} />
          </div>

          <form className={styles.chatComposer} onSubmit={handleFormSubmit}>
            <textarea
              className={styles.chatTextarea}
              rows={2}
              value={inputValue}
              placeholder={t("fv/events:library.chat.inputPlaceholder")}
              aria-label={t("fv/events:library.chat.inputAria")}
              onChange={(e) => setInputValue(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void submitPrompt(inputValue);
                }
              }}
            />
            {generating ? (
              <button
                type="button"
                className={controls.button}
                onClick={() => abortRef.current?.abort()}
              >
                <Square size={14} aria-hidden />
                <span>{t("fv/events:library.chat.stop")}</span>
              </button>
            ) : (
              <button
                type="submit"
                className={`${controls.button} ${controls.primary}`}
                disabled={!inputValue.trim()}
              >
                <Send size={14} aria-hidden />
                <span>{t("fv/events:library.chat.send")}</span>
              </button>
            )}
          </form>
        </div>
      )}
    </div>
  );
}
