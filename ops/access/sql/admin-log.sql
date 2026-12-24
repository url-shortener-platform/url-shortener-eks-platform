-- 6-2e 관리 계정 DDL 기록(탐지용). first-time.sql 다음에 master가 실행한다.
-- log_statement는 superuser 전용 설정이라 관리 계정이 세션에서 끄거나 지우지 못한다(R1 ③j·③k).
-- R1: rds_superuser를 흉내 낸 비superuser는 이 문장을 실행하지 못했다. R2(prod RDS)에서 rds_superuser로 되는지 본다.
-- 안 되면 대안을 고른다(사이트 65 #s6p-t2e-r1 ①): 파라미터 그룹 전체 ddl(앱 DDL 비밀번호 위험), pgaudit 역할 단위,
-- 또는 ops-sweep의 pg_auth_members 대조만. IAM 토큰을 쓰므로 관리 계정 DDL에는 비밀번호가 없다.
ALTER ROLE ops_access_admin SET log_statement = 'ddl';
