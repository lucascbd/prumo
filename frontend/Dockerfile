FROM node:22-alpine AS build
WORKDIR /build
COPY src/ src/
COPY build.sh tailwind.config.js tailwind.input.css index.html ./
COPY tools/ tools/
RUN MINIFY=1 sh build.sh

FROM nginx:alpine
RUN rm /etc/nginx/conf.d/default.conf
COPY nginx.conf /etc/nginx/conf.d/fiscio.conf
COPY manifest.json firebase-messaging-sw.js \
     icon-32.png icon-192.png icon-512.png badge-96.png \
     /usr/share/nginx/html/
COPY brand/ /usr/share/nginx/html/brand/
COPY --from=build /build/dist/ /usr/share/nginx/html/
EXPOSE 80
