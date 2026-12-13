# User guide

A quick tour of AI Comic Maker, from the first start to the finished comic. The screenshots show
*The Observers*, a 25-page comic made with the app.

The app has one tab per step. Work through them in order; you can always go back, change something and continue.

## Setup

![Setup tab](screenshots/1-setup.png)

At first start the app asks for a **storage folder**: engines and models are downloaded there. If you already have
models on disk, choose the folder that contains them: models anywhere inside it are found and reused.

- **Language model**: the AI that writes the story with you. Choose *Local (llama.cpp)* and download a model from
  the list (or pick a `.gguf` file you already have), or add a remote provider: any OpenAI-compatible API such as
  OpenRouter, OpenAI or a local Ollama / LM Studio. *Test connection* checks that it answers.
- **Engines**: download `llama-server` (runs local language models) and `sd-cli` (draws the images).
- **Image model**: download one from the catalog, or *Use existing files...* if you have it already.
  *Images per request* is how many alternatives the app draws each time you ask for an image.

When everything is in place the bottom line turns green: create a project with **New project →** (an empty folder:
the project lives there, with all its images).

## 1 · Story

![Story tab](screenshots/2-story.png)

Give the comic a **title**, describe the **story idea** (even roughly), and set the number of pages, the page grid,
the reading order (western or manga), the art style and the **balloon language**.

Then talk with the AI on the right: press **Send** and it asks the questions that help most to shape the story;
answer, add details, change your mind. The AI answers in the language you write in. Long discussions are summarized
automatically, or by hand with *Compact discussion*.

When you are happy, press **Generate layout →**: the AI plans the story and writes every page, with panels, image
prompts and dialogue in the balloon language.

## 2 · Layout

![Layout tab](screenshots/3-layout.png)

Everything the AI wrote can be changed here. Pick a page on the left and a panel in the page preview, then edit:

- **position and size** of the panel in the page grid (red text under the preview tells you about holes or overlaps);
- the **image prompt** (English works best; characters are written as `@Name`, *Insert character* adds one);
- the **balloons**: kind (speech, thought, caption, sound effect), speaker, text and position in the panel.

**Balloon languages**: the comic can have its text in several languages. *Balloon language* switches between them
(a ✓ marks the ones that already have text); *Translate with AI...* translates the current language into another one.
Every text stays editable by hand.

## 3 · Characters

![Characters tab](screenshots/4-characters.png)

The characters the AI found in the story, each with its `@tag` and description. For each one:

1. optionally add **your own reference images** (a sketch, a photo, an earlier drawing);
2. **Write the prompt with AI** turns the description into an image prompt, which you can edit;
3. **Generate images** and click the result you like: the starred (★) image is used as a reference in every panel
   where the character appears, so they look the same throughout the comic.

## 4 · Panels

![Panels tab](screenshots/5-panels.png)

All the panels in reading order. Select one, adjust its prompt if needed, and press **Generate images**
(or *Generate all missing panels* to let the app work through the whole comic). Click the image to use (★);
the × on a thumbnail deletes it.

Under the prompt you see exactly what is sent to the image model, with the character reference images.
Speech and thought balloons are drawn **empty** by the image model, at their position and pointing at the speaker;
the app then finds them and writes the text inside. The green line tells you how many balloons it found in the chosen
image: the ones it cannot find, and all captions and sound effects, are drawn by the app.

## 5 · Export

![Export tab](screenshots/6-export.png)

Preview each page with its lettering, in any balloon language, then export:

- **PDF**, for reading on screen or printing;
- **EPUB** (fixed layout), for e-readers and tablets;
- **PNG**, one image per page in a folder.

File names include the language, so exports in different languages do not overwrite each other.
**Advanced...** sets the page width and the image format inside the EPUB (JPEG, smaller; or PNG, lossless).
