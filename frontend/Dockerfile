FROM nginx:alpine

COPY index.html styles.css app.js /usr/share/nginx/html/
RUN sed -i 's/listen\s*80;/listen 3000;/' /etc/nginx/conf.d/default.conf

EXPOSE 3000
CMD ["nginx", "-g", "daemon off;"]