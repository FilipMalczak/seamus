# Image attachments manual verification

This showcase verifies transport and durable rendering independently of provider behavior. The steerable provider advertises image input, but its script does not inspect image semantics.

1. Create a new Agent with **Model & Inference → Provider** set to `steerable` and choose the listed `steerable` model.
2. In the chat composer, attach two still images (one JPEG and one PNG) and send them without text. Confirm the message is accepted and both original previews render in the user bubble.
3. Send a text-plus-image message. Confirm the text and preview share one bubble, and the composer clears staged files only after acceptance.
4. Reload the page and confirm both image-only and text-plus-image bubbles still render.
5. Branch before/after an image bubble and confirm the resulting transcript contains either the entire user message and its original attachment or neither; do not expect the steerable scripted response to describe the image.
6. Export and import the session from the sidebar. Confirm the imported transcript renders the original image previews.
7. Try an animated GIF and confirm the request is rejected with a clear error and no user event is added.

The picker is available only for models listed by the active provider with `image` in their input modalities. Configurable count and aggregate-byte limits are in **Harness & Behavior**.
