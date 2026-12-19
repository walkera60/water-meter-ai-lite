import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .const import DOMAIN

class ConfigFlow(config_entries.ConfigFlow,domain=DOMAIN):
    VERSION=1
    async def async_step_user(self,user_input=None):
        errors={}
        if user_input:
            url=user_input[CONF_URL].rstrip('/')
            try:
                session=async_get_clientsession(self.hass)
                async with session.get(url+'/api/status',timeout=5) as response:
                    if response.status!=200: errors['base']='cannot_connect'
                    else:
                        await self.async_set_unique_id(url)
                        self._abort_if_unique_id_configured()
                        return self.async_create_entry(title='Water Meter AI Lite',data={CONF_URL:url})
            except Exception: errors['base']='cannot_connect'
        return self.async_show_form(step_id='user',data_schema=vol.Schema({vol.Required(CONF_URL,default='http://local-water-meter-ai-lite:8099'):str}),errors=errors)
