ARG NGINX_BASE=nginx:alpine@sha256:15306c4d74667b1bc983f3683fd35331b2eceb1325c860df6905b568b3a0ebbb
FROM ${NGINX_BASE}
COPY nginx.conf /etc/nginx/nginx.conf
COPY frontend/ /srv/haigong/
USER 101:101
EXPOSE 8080
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
