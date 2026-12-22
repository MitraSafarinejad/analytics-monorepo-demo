FROM nginx:alpine

COPY index.html styles.css app.js sources.js /usr/share/nginx/html/
COPY vendor /usr/share/nginx/html/vendor
COPY nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 3000
CMD ["nginx", "-g", "daemon off;"]
