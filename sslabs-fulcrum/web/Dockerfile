FROM nginx:alpine
# Rendered at start by the image's 20-envsubst-on-templates.sh. Only these
# three are substituted, so nginx's own $variables are left alone.
ENV NGINX_ENVSUBST_FILTER="RPC_BASIC_AUTH|NODE_RPC_URL|FULCRUM_STATS_URL"
# default.conf.in, not *.template, in this repo: umbrelOS renders an app's own
# *.template files, and this one is for nginx inside the image only.
COPY default.conf.in /etc/nginx/templates/default.conf.template
COPY 16-settings.envsh /docker-entrypoint.d/16-settings.envsh
RUN chmod 755 /docker-entrypoint.d/16-settings.envsh
COPY index.html /usr/share/nginx/html/index.html
COPY manifest.webmanifest icon-192.png icon-512.png apple-touch-icon.png /usr/share/nginx/html/
EXPOSE 80
