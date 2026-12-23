FROM nginx:alpine

COPY index.html styles.css dashboard.css locales.js app.js sources.js dashboard.js /usr/share/nginx/html/
COPY vendor /usr/share/nginx/html/vendor
COPY nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 3000
CMD ["nginx", "-g", "daemon off;"]
