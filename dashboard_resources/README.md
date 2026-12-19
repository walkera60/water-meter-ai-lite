# Optional dashboard cards

The two JavaScript files in this directory add an image archive navigator and
water/cost history charts. They are optional: the example dashboards also use
Home Assistant's built-in cards.

To register the cards, copy the `.js` files into your Home Assistant
configuration's `www` directory, then add each as a **JavaScript module** under
**Settings → Dashboards → Resources** using `/local/<filename>.js`.

Add the archive card with `type: custom:water-meter-archive-card`. Its camera,
date selector, navigation buttons, image-count sensor, and archive-status
sensor are integration entities. If their entity IDs differ from the sample
defaults, select the matching entities from your own Home Assistant instance.
The card requires no input boolean, automation, add-on-specific URL, or
installation-specific helper.

The history card uses the authenticated Home Assistant WebSocket service
registered by the integration. No browser token or direct app URL is embedded.
