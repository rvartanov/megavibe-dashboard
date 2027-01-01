# Setting up AI services

Nederlands: [ai-services.nl.md](ai-services.nl.md). All details: [Concierge](domains/concierge.md#the-ai-inside-mvd).

The Concierge needs an AI service that gives the answers. You choose which. Until you do everything is off,
and nothing goes to any service.

## Which one do I choose?

| Service | What you need | What it costs | Where your data go |
| --- | --- | --- | --- |
| [Anthropic (Claude)](#anthropic-openai-google-and-xai) | a key | per use | Anthropic; keeps it for 30 days |
| [OpenAI](#anthropic-openai-google-and-xai) | a key | per use | OpenAI; can keep it for up to 30 days to look for abuse |
| [Google (Gemini)](#anthropic-openai-google-and-xai) | a key, in a project with billing on | per use | Google; keeps it for 55 days to look for abuse |
| [xAI (Grok)](#anthropic-openai-google-and-xai) | a key | per use | xAI; keeps it for 30 days to look for abuse |
| [OpenRouter](#openrouter) | a key | per use; models that end in `:free` are free | OpenRouter, and the provider of the model |
| [Own AI server (such as Ollama)](#an-ai-server-of-your-own-such-as-ollama) | a program of your own, such as Ollama | nothing, or what you pay there | only that address |
| [GatewaySynergy](#gatewaysynergy) | a GatewaySynergy of your own | depends on the model | your gateway, and the provider of the model |
| [Claude Code](#claude-code) | a Claude plan, and somebody who installs it on the server | your plan | Anthropic |
| [Muse](#muse) | a server of your own that already talks with Muse | nothing in MVD | that server, and Meta |

**Not sure?** Take Anthropic, OpenAI, Google or xAI: a key is enough. If nothing may go outside, take a program on a
machine of your own.

**What goes along** is the same with every service: the conversation, and what the Concierge looks up for it, such as pages,
tasks, machines and logs. The value of a secret in the vault never does. What the Concierge may do is the same with every
service too.

## How to begin

1. Go to **Settings > Concierge**.
2. Choose a service at **AI that answers as the Concierge**. The page then says where your data go.
3. Fill in what the service asks for (see below) and press **Save**.
4. Choose a **Model**. The list comes from the service itself, so it shows only when the key or the address is right.
5. Open **More choices** and look at the **Spending limit per month**. It starts at 100 dollars; set it lower when that is too much.
   Press **Save** again.
6. Ask the Concierge a question. Under the answer stands which service and which model gave it.

When something is not right, the card says what.

## What it costs

- When you pay per use, a longer question or a larger model costs more. **How much it thinks** counts too.
- MVD keeps count and stops before the limit of the month is reached. That limit is for all services together. With many
  models there is no answer below about two dollars; with OpenRouter and GatewaySynergy that can already be so below about four.
- Set a limit at the service itself too, where it has one. That is your second brake.
- A plan and a machine of your own cost no dollars in MVD. There only **Answers per hour for everyone together** holds it back.

## Per service

### Anthropic, OpenAI, Google and xAI

1. Make an account at the service, with credit or a way to pay. A plan for its chat app, such as Claude, ChatGPT, Gemini or Grok, is
   something else and does not count here.
2. Make a **separate key (API key) for MVD** there, best in a project of its own with a limit. Then you can end it by itself.
   - Anthropic: [platform.claude.com](https://platform.claude.com/)
   - OpenAI: [platform.openai.com](https://platform.openai.com/)
   - Google: [aistudio.google.com](https://aistudio.google.com/)
   - xAI: [console.x.ai](https://console.x.ai/)
3. Paste the key in MVD, or choose it from the vault, and press **Save**.

With **Google**, take a project with billing on. Without it Google may learn from what you ask. With **xAI**, one very long
answer can go a little over the limit of the month.

### OpenRouter

One key for models of many providers.

1. Make a key at [openrouter.ai](https://openrouter.ai/), with a limit.
2. Paste it in MVD and press **Save**.

MVD asks only for providers that collect no data, as OpenRouter knows it. When a model has none, MVD says so; choose another
one then. With free models (`:free`) that happens soonest.

### An AI server of your own, such as Ollama

1. See that the program runs and has a model that can use tools.
2. Choose **Own AI server (such as Ollama)** in MVD and enter the address, for example `http://127.0.0.1:11434/v1` when Ollama runs on the same machine as MVD. Outside your own network it
   has to be `https`.
3. Enter the two prices: `0` when it costs nothing. A key is needed only when the address asks for one.
4. Press **Save**.

### GatewaySynergy

1. Make an application for MVD in GatewaySynergy, with only the models it may use and a limit in dollars.
2. Enter the address and the key in MVD and press **Save**.

Muse can be one of those models, as `sub-muse-…`. Choose a side chat for MVD in GatewaySynergy first. The questions of everybody who
uses the Concierge then go to that Muse; for only your own, choose [Muse](#muse) itself.

### Claude Code

With this the Concierge uses a Claude plan instead of a key. **A plan is only for the person who has it:** do not let others use
the Concierge with it.

The program has to be installed and signed in on the server first; whoever looks after the server does that
([how](domains/concierge.md#claude-code)). Then choose it in MVD and press **Save**. Turn off extra paid use in your account
at Anthropic: MVD cannot hold that back itself.

### Muse

1. Make a new chat in Muse, only for the Concierge. Do not take your main chat. It does not show up in MVD by itself: ask
   the administrator of the server that talks with Muse to add it there.
2. Choose Muse in MVD, enter the address of the server that talks with Muse and press **Save**.
3. Press **Sign in at Muse**. Sign in there and allow only that one chat.
4. Choose that chat at **Side chat at Muse** and press **Save** again.

Only the questions of whoever signed in go to Muse. For others, and for what the Concierge begins by itself, you need a
fallback. Muse remembers what you ask and can use it in another chat.

## Choosing a fallback

A fallback takes over when the first service cannot answer, for example because it has a fault or its credit is used up.

1. Enter the key or the address of the second service first and press **Save**.
2. Open **More choices** and choose the service and a model at **Fallback, when the first choice cannot**.
3. Does the first choice cost nothing and the fallback does? Then it works only after your yes to that question.
4. Press **Save**.

The same data then go to the second service too. What was done already is not done again. Under the answer stands who gave it and why it
changed. Reaching the limit of the month is no reason to change.

## When it does not work

| What you see | What you do |
| --- | --- |
| the key is refused | make a new one at the service and paste it in MVD |
| no credit, or a limit reached at the service | add credit, or raise the limit there |
| the service cannot be reached | check the address, or try again later |
| no models in the list | save the key or the address first; then see whether it is right |
| the limit of the month is reached | raise it in MVD, or wait for the next month |
| too little is left of the limit | raise it in MVD; waiting does not help when it is lower than one question can cost |
| Claude Code is not installed on this machine | let whoever manages the server install it, or choose another service |
| the first choice could not answer, and the fallback could not either | check the key, the address and the credit of both |
| the side chat at Muse is gone | choose another one; until then MVD sends nothing |

## Turning it off

Choose **Off** at **AI that answers as the Concierge** and press **Save**. To stop at once, use **Stop the AI now** on the page of the
Concierge. End a key that you no longer use at the service itself too.
