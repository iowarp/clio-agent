---
title: "A voice for CLIO"
description: "The Talking face plugin reads the agent's answers aloud with a face, and lets you talk back. The key it needs, what its card says, and where it works."
source: https://clio.iowarp.ai/docs/plugins/a-voice-for-clio/
---

# A voice for CLIO

The Talking face plugin reads the agent's answers aloud with a face, and lets you talk back. The key it needs, what its card says, and where it works.

**Talking face** is a plugin of the CLIO marketplace. It adds a tab with a face that reads the agent's answers aloud while they are written. You answer by typing, or with the tab's **Talk** button. With **Full view** the face covers the conversation, and CLIO becomes something you talk with.

The face and its voice come from [Anam](https://anam.ai), a service you need an account with.

## Start it

1. Make an account at [lab.anam.ai](https://lab.anam.ai) and copy an API key.
2. Add **Talking face** from **Plugins**, for one conversation or for the workspace. Its card asks for the key.
3. Open a conversation, and the **Face** tab among the tabs of the panel on the right.
4. Choose **Start**. The first time, CLIO asks whether the plugin may send data to `api.anam.ai`: that is how it asks for a session.
5. Type a message, or choose **Talk** and speak. **Talk** uses the same dictation as the microphone button of the message box, which has its set-up.

## What it reads

- The answers that are written from the moment you choose **Start**, a sentence at a time. Older answers stay silent.
- Headings and the items of a list, with their numbers. Of a link it reads the words, and of an address the name of the site.
- The agent's visible thinking, when you turn on **Read its visible thinking too**. What it has not said when the answer begins, it leaves out.

It leaves out code blocks, tables, formulas on lines of their own, and everything the agent does with its tools. They are in the conversation.

It falls silent when you choose **Talk**, and about a second after you send a message.

## The minutes of a session

Anam counts the time a session is open, also while nobody speaks. So the face is there only between **Start** and **Stop**, and the tab shows the time used. A session also ends:

- after a minute in which nobody spoke and the agent was not at work
- after five minutes
- when you close the tab, or go to another conversation

You change both times on the plugin's page, and with them the face and the voice, by their ids at lab.anam.ai. When your plan has no minutes left, or another session is open with your key, the tab says so.

## What the card says

| The card says | Why |
|---|---|
| It goes online to `api.anam.ai` and `connect.anam.ai` | The face comes from there |
| It uses your Anam API key on `api.anam.ai` | CLIO keeps the key and adds it to the request. The page gets a token for one session, never the key |
| It can open live connections to any computer | The picture and the voice come that way, and no browser can limit where such a connection goes |
| It reads the agent's answers and visible thinking | To say them. What is read aloud is sent to Anam |
| It sends what you say as your message | When you stop talking. A switch above the page turns that off, and your words then wait in the message box |
| It can see when a conversation starts, ends or is branched | To notice your next message and fall silent |

It does not ask for your microphone. CLIO's own dictation listens, and the page never hears you.

## Where it works

It needs live connections (WebRTC), which current browsers have.

> **Note**
>
> The Linux desktop app has no live connections, and the tab says so there. Open CLIO in a browser instead.

A network that blocks live video needs UDP port 3478 open, or `turn.cloudflare.com` on port 443.
