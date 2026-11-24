--
-- PostgreSQL database dump
--

\restrict 2tozvUSSLuWbO0rO1f7aGAWZa35hN9ceiONxhj9Ppep8nIfIYMA6go6otyOhHvu

-- Dumped from database version 18.6
-- Dumped by pg_dump version 18.6

-- Started on 2026-11-22 13:43:52

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- TOC entry 3 (class 3079 OID 16426)
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;


--
-- TOC entry 5260 (class 0 OID 0)
-- Dependencies: 3
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: 
--

COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement and index searching based on trigrams';


--
-- TOC entry 2 (class 3079 OID 16388)
-- Name: pgcrypto; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;


--
-- TOC entry 5261 (class 0 OID 0)
-- Dependencies: 2
-- Name: EXTENSION pgcrypto; Type: COMMENT; Schema: -; Owner: 
--

COMMENT ON EXTENSION pgcrypto IS 'cryptographic functions';


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- TOC entry 229 (class 1259 OID 16678)
-- Name: caregivers; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.caregivers (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    patient_id uuid NOT NULL,
    caregiver_id uuid NOT NULL,
    notify_on_missed boolean DEFAULT true NOT NULL,
    CONSTRAINT caregivers_check CHECK ((patient_id <> caregiver_id))
);


ALTER TABLE public.caregivers OWNER TO postgres;

--
-- TOC entry 222 (class 1259 OID 16525)
-- Name: devices; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.devices (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    serial_number text NOT NULL,
    owner_id uuid,
    name text DEFAULT 'My bottle'::text NOT NULL,
    firmware_version text DEFAULT '1.0'::text NOT NULL,
    last_seen_at timestamp with time zone,
    device_secret_hash text NOT NULL,
    pairing_code_hash text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.devices OWNER TO postgres;

--
-- TOC entry 228 (class 1259 OID 16654)
-- Name: dose_logs; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.dose_logs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    schedule_id uuid NOT NULL,
    scheduled_at timestamp with time zone NOT NULL,
    taken_at timestamp with time zone,
    status text DEFAULT 'pending'::text NOT NULL,
    source text,
    CONSTRAINT dose_logs_source_check CHECK ((source = ANY (ARRAY['device'::text, 'app'::text, 'auto'::text]))),
    CONSTRAINT dose_logs_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'taken'::text, 'missed'::text, 'skipped'::text, 'late'::text])))
);


ALTER TABLE public.dose_logs OWNER TO postgres;

--
-- TOC entry 224 (class 1259 OID 16555)
-- Name: medicine_catalog; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.medicine_catalog (
    id integer NOT NULL,
    name text NOT NULL,
    generic_name text,
    strength text,
    form text,
    uses text,
    warnings text
);


ALTER TABLE public.medicine_catalog OWNER TO postgres;

--
-- TOC entry 223 (class 1259 OID 16554)
-- Name: medicine_catalog_id_seq; Type: SEQUENCE; Schema: public; Owner: postgres
--

CREATE SEQUENCE public.medicine_catalog_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.medicine_catalog_id_seq OWNER TO postgres;

--
-- TOC entry 5262 (class 0 OID 0)
-- Dependencies: 223
-- Name: medicine_catalog_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: postgres
--

ALTER SEQUENCE public.medicine_catalog_id_seq OWNED BY public.medicine_catalog.id;


--
-- TOC entry 225 (class 1259 OID 16567)
-- Name: medicines; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.medicines (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    catalog_id integer,
    name text NOT NULL,
    pills_amount_taken integer DEFAULT 1 CONSTRAINT medicines_pills_per_dose_not_null NOT NULL,
    notes text,
    CONSTRAINT medicines_pills_amount_taken_check CHECK ((pills_amount_taken > 0))
);


ALTER TABLE public.medicines OWNER TO postgres;

--
-- TOC entry 232 (class 1259 OID 16745)
-- Name: notifications; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.notifications (
    id text NOT NULL,
    user_id uuid NOT NULL,
    type text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    read_at timestamp with time zone,
    medicine_name text,
    slot_number integer,
    scheduled_at timestamp with time zone,
    patient_id uuid,
    CONSTRAINT notifications_type_check CHECK ((type = ANY (ARRAY['dose_due'::text, 'dose_missed'::text, 'low_supply'::text, 'device_offline'::text, 'caregiver_missed'::text])))
);


ALTER TABLE public.notifications OWNER TO postgres;

--
-- TOC entry 230 (class 1259 OID 16702)
-- Name: refresh_tokens; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.refresh_tokens (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    token_hash text NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone
);


ALTER TABLE public.refresh_tokens OWNER TO postgres;

--
-- TOC entry 233 (class 1259 OID 16765)
-- Name: schedule_events; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.schedule_events (
    id uuid DEFAULT gen_random_uuid() CONSTRAINT device_events_id_not_null NOT NULL,
    device_id uuid CONSTRAINT device_events_device_id_not_null NOT NULL,
    slot_number integer,
    type text CONSTRAINT device_events_type_not_null NOT NULL,
    occurred_at timestamp with time zone CONSTRAINT device_events_occurred_at_not_null NOT NULL,
    matched_dose_id uuid,
    schedule_id uuid,
    CONSTRAINT device_events_type_check CHECK ((type = ANY (ARRAY['slot_opened'::text, 'slot_closed'::text, 'reminder_started'::text, 'reminder_ignored'::text, 'sensor_error'::text])))
);


ALTER TABLE public.schedule_events OWNER TO postgres;

--
-- TOC entry 227 (class 1259 OID 16619)
-- Name: schedules; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.schedules (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    medicine_id uuid NOT NULL,
    slot_id uuid NOT NULL,
    times jsonb NOT NULL,
    days_of_week jsonb DEFAULT '[1, 2, 3, 4, 5, 6, 7]'::jsonb NOT NULL,
    start_date date NOT NULL,
    end_date date,
    every_n_days integer DEFAULT 1 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    CONSTRAINT schedules_check CHECK (((end_date IS NULL) OR (end_date >= start_date))),
    CONSTRAINT schedules_days_of_week_check CHECK ((jsonb_typeof(days_of_week) = 'array'::text)),
    CONSTRAINT schedules_every_n_days_check CHECK ((every_n_days >= 1)),
    CONSTRAINT schedules_times_check CHECK ((jsonb_typeof(times) = 'array'::text))
);


ALTER TABLE public.schedules OWNER TO postgres;

--
-- TOC entry 226 (class 1259 OID 16593)
-- Name: slots; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.slots (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    device_id uuid NOT NULL,
    slot_number integer NOT NULL,
    medicine_id uuid,
    pills_remaining integer DEFAULT 0 NOT NULL,
    CONSTRAINT slots_pills_remaining_check CHECK ((pills_remaining >= 0)),
    CONSTRAINT slots_slot_number_check CHECK ((slot_number >= 1))
);


ALTER TABLE public.slots OWNER TO postgres;

--
-- TOC entry 231 (class 1259 OID 16722)
-- Name: user_settings; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.user_settings (
    user_id uuid NOT NULL,
    snooze_min integer DEFAULT 10 NOT NULL,
    missed_after_min integer DEFAULT 60 NOT NULL,
    low_supply_pills integer DEFAULT 5 NOT NULL,
    buzzer boolean DEFAULT true NOT NULL,
    led_color text DEFAULT 'blue'::text NOT NULL,
    quiet_hours_start time without time zone,
    quiet_hours_end time without time zone
);


ALTER TABLE public.user_settings OWNER TO postgres;

--
-- TOC entry 221 (class 1259 OID 16507)
-- Name: users; Type: TABLE; Schema: public; Owner: postgres
--

CREATE TABLE public.users (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    email text NOT NULL,
    password_hash text NOT NULL,
    full_name text NOT NULL,
    timezone text DEFAULT 'UTC'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    role smallint DEFAULT 1 NOT NULL,
    phone_number character varying(20),
    CONSTRAINT users_role_check CHECK ((role = ANY (ARRAY[0, 1, 2])))
);


ALTER TABLE public.users OWNER TO postgres;

--
-- TOC entry 4994 (class 2604 OID 16558)
-- Name: medicine_catalog id; Type: DEFAULT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.medicine_catalog ALTER COLUMN id SET DEFAULT nextval('public.medicine_catalog_id_seq'::regclass);


--
-- TOC entry 5250 (class 0 OID 16678)
-- Dependencies: 229
-- Data for Name: caregivers; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.caregivers (id, patient_id, caregiver_id, notify_on_missed) FROM stdin;
\.


--
-- TOC entry 5243 (class 0 OID 16525)
-- Dependencies: 222
-- Data for Name: devices; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.devices (id, serial_number, owner_id, name, firmware_version, last_seen_at, device_secret_hash, pairing_code_hash, created_at) FROM stdin;
\.


--
-- TOC entry 5249 (class 0 OID 16654)
-- Dependencies: 228
-- Data for Name: dose_logs; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.dose_logs (id, schedule_id, scheduled_at, taken_at, status, source) FROM stdin;
\.


--
-- TOC entry 5245 (class 0 OID 16555)
-- Dependencies: 224
-- Data for Name: medicine_catalog; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.medicine_catalog (id, name, generic_name, strength, form, uses, warnings) FROM stdin;
\.


--
-- TOC entry 5246 (class 0 OID 16567)
-- Dependencies: 225
-- Data for Name: medicines; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.medicines (id, user_id, catalog_id, name, pills_amount_taken, notes) FROM stdin;
\.


--
-- TOC entry 5253 (class 0 OID 16745)
-- Dependencies: 232
-- Data for Name: notifications; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.notifications (id, user_id, type, created_at, read_at, medicine_name, slot_number, scheduled_at, patient_id) FROM stdin;
\.


--
-- TOC entry 5251 (class 0 OID 16702)
-- Dependencies: 230
-- Data for Name: refresh_tokens; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.refresh_tokens (id, user_id, token_hash, expires_at, revoked_at) FROM stdin;
\.


--
-- TOC entry 5254 (class 0 OID 16765)
-- Dependencies: 233
-- Data for Name: schedule_events; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.schedule_events (id, device_id, slot_number, type, occurred_at, matched_dose_id, schedule_id) FROM stdin;
\.


--
-- TOC entry 5248 (class 0 OID 16619)
-- Dependencies: 227
-- Data for Name: schedules; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.schedules (id, medicine_id, slot_id, times, days_of_week, start_date, end_date, every_n_days, is_active) FROM stdin;
\.


--
-- TOC entry 5247 (class 0 OID 16593)
-- Dependencies: 226
-- Data for Name: slots; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.slots (id, device_id, slot_number, medicine_id, pills_remaining) FROM stdin;
\.


--
-- TOC entry 5252 (class 0 OID 16722)
-- Dependencies: 231
-- Data for Name: user_settings; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.user_settings (user_id, snooze_min, missed_after_min, low_supply_pills, buzzer, led_color, quiet_hours_start, quiet_hours_end) FROM stdin;
\.


--
-- TOC entry 5242 (class 0 OID 16507)
-- Dependencies: 221
-- Data for Name: users; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.users (id, email, password_hash, full_name, timezone, created_at, role, phone_number) FROM stdin;
\.


--
-- TOC entry 5263 (class 0 OID 0)
-- Dependencies: 223
-- Name: medicine_catalog_id_seq; Type: SEQUENCE SET; Schema: public; Owner: postgres
--

SELECT pg_catalog.setval('public.medicine_catalog_id_seq', 1, false);


--
-- TOC entry 5060 (class 2606 OID 16691)
-- Name: caregivers caregivers_patient_id_caregiver_id_key; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.caregivers
    ADD CONSTRAINT caregivers_patient_id_caregiver_id_key UNIQUE (patient_id, caregiver_id);


--
-- TOC entry 5062 (class 2606 OID 16689)
-- Name: caregivers caregivers_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.caregivers
    ADD CONSTRAINT caregivers_pkey PRIMARY KEY (id);


--
-- TOC entry 5074 (class 2606 OID 16779)
-- Name: schedule_events device_events_device_id_slot_number_type_occurred_at_key; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedule_events
    ADD CONSTRAINT device_events_device_id_slot_number_type_occurred_at_key UNIQUE (device_id, slot_number, type, occurred_at);


--
-- TOC entry 5076 (class 2606 OID 16777)
-- Name: schedule_events device_events_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedule_events
    ADD CONSTRAINT device_events_pkey PRIMARY KEY (id);


--
-- TOC entry 5033 (class 2606 OID 16545)
-- Name: devices devices_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.devices
    ADD CONSTRAINT devices_pkey PRIMARY KEY (id);


--
-- TOC entry 5035 (class 2606 OID 16547)
-- Name: devices devices_serial_number_key; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.devices
    ADD CONSTRAINT devices_serial_number_key UNIQUE (serial_number);


--
-- TOC entry 5054 (class 2606 OID 16668)
-- Name: dose_logs dose_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.dose_logs
    ADD CONSTRAINT dose_logs_pkey PRIMARY KEY (id);


--
-- TOC entry 5056 (class 2606 OID 16670)
-- Name: dose_logs dose_logs_schedule_id_scheduled_at_key; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.dose_logs
    ADD CONSTRAINT dose_logs_schedule_id_scheduled_at_key UNIQUE (schedule_id, scheduled_at);


--
-- TOC entry 5040 (class 2606 OID 16564)
-- Name: medicine_catalog medicine_catalog_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.medicine_catalog
    ADD CONSTRAINT medicine_catalog_pkey PRIMARY KEY (id);


--
-- TOC entry 5043 (class 2606 OID 16581)
-- Name: medicines medicines_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.medicines
    ADD CONSTRAINT medicines_pkey PRIMARY KEY (id);


--
-- TOC entry 5072 (class 2606 OID 16758)
-- Name: notifications notifications_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_pkey PRIMARY KEY (id);


--
-- TOC entry 5065 (class 2606 OID 16713)
-- Name: refresh_tokens refresh_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.refresh_tokens
    ADD CONSTRAINT refresh_tokens_pkey PRIMARY KEY (id);


--
-- TOC entry 5067 (class 2606 OID 16715)
-- Name: refresh_tokens refresh_tokens_token_hash_key; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.refresh_tokens
    ADD CONSTRAINT refresh_tokens_token_hash_key UNIQUE (token_hash);


--
-- TOC entry 5052 (class 2606 OID 16641)
-- Name: schedules schedules_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedules
    ADD CONSTRAINT schedules_pkey PRIMARY KEY (id);


--
-- TOC entry 5046 (class 2606 OID 16607)
-- Name: slots slots_device_id_slot_number_key; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.slots
    ADD CONSTRAINT slots_device_id_slot_number_key UNIQUE (device_id, slot_number);


--
-- TOC entry 5048 (class 2606 OID 16605)
-- Name: slots slots_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.slots
    ADD CONSTRAINT slots_pkey PRIMARY KEY (id);


--
-- TOC entry 5069 (class 2606 OID 16739)
-- Name: user_settings user_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.user_settings
    ADD CONSTRAINT user_settings_pkey PRIMARY KEY (user_id);


--
-- TOC entry 5029 (class 2606 OID 16524)
-- Name: users users_email_key; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_email_key UNIQUE (email);


--
-- TOC entry 5031 (class 2606 OID 16522)
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- TOC entry 5037 (class 1259 OID 16566)
-- Name: idx_catalog_generic_trgm; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_catalog_generic_trgm ON public.medicine_catalog USING gin (generic_name public.gin_trgm_ops);


--
-- TOC entry 5038 (class 1259 OID 16565)
-- Name: idx_catalog_name_trgm; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_catalog_name_trgm ON public.medicine_catalog USING gin (name public.gin_trgm_ops);


--
-- TOC entry 5077 (class 1259 OID 16800)
-- Name: idx_device_events_schedule; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_device_events_schedule ON public.schedule_events USING btree (schedule_id);


--
-- TOC entry 5036 (class 1259 OID 16553)
-- Name: idx_devices_owner; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_devices_owner ON public.devices USING btree (owner_id);


--
-- TOC entry 5057 (class 1259 OID 16676)
-- Name: idx_dose_logs_due; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_dose_logs_due ON public.dose_logs USING btree (scheduled_at) WHERE (status = 'pending'::text);


--
-- TOC entry 5058 (class 1259 OID 16677)
-- Name: idx_dose_logs_history; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_dose_logs_history ON public.dose_logs USING btree (schedule_id, scheduled_at DESC);


--
-- TOC entry 5041 (class 1259 OID 16592)
-- Name: idx_medicines_user; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_medicines_user ON public.medicines USING btree (user_id);


--
-- TOC entry 5070 (class 1259 OID 16764)
-- Name: idx_notifications_user; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_notifications_user ON public.notifications USING btree (user_id, created_at DESC);


--
-- TOC entry 5063 (class 1259 OID 16721)
-- Name: idx_refresh_user; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_refresh_user ON public.refresh_tokens USING btree (user_id);


--
-- TOC entry 5049 (class 1259 OID 16653)
-- Name: idx_schedules_active; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_schedules_active ON public.schedules USING btree (is_active) WHERE is_active;


--
-- TOC entry 5050 (class 1259 OID 16652)
-- Name: idx_schedules_slot; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_schedules_slot ON public.schedules USING btree (slot_id);


--
-- TOC entry 5044 (class 1259 OID 16618)
-- Name: idx_slots_medicine; Type: INDEX; Schema: public; Owner: postgres
--

CREATE INDEX idx_slots_medicine ON public.slots USING btree (medicine_id);


--
-- TOC entry 5086 (class 2606 OID 16697)
-- Name: caregivers caregivers_caregiver_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.caregivers
    ADD CONSTRAINT caregivers_caregiver_id_fkey FOREIGN KEY (caregiver_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- TOC entry 5087 (class 2606 OID 16692)
-- Name: caregivers caregivers_patient_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.caregivers
    ADD CONSTRAINT caregivers_patient_id_fkey FOREIGN KEY (patient_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- TOC entry 5092 (class 2606 OID 16780)
-- Name: schedule_events device_events_device_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedule_events
    ADD CONSTRAINT device_events_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.devices(id) ON DELETE CASCADE;


--
-- TOC entry 5093 (class 2606 OID 16785)
-- Name: schedule_events device_events_matched_dose_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedule_events
    ADD CONSTRAINT device_events_matched_dose_id_fkey FOREIGN KEY (matched_dose_id) REFERENCES public.dose_logs(id) ON DELETE SET NULL;


--
-- TOC entry 5094 (class 2606 OID 16795)
-- Name: schedule_events device_events_schedule_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedule_events
    ADD CONSTRAINT device_events_schedule_id_fkey FOREIGN KEY (schedule_id) REFERENCES public.schedules(id) ON DELETE SET NULL;


--
-- TOC entry 5078 (class 2606 OID 16548)
-- Name: devices devices_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.devices
    ADD CONSTRAINT devices_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.users(id) ON DELETE SET NULL;


--
-- TOC entry 5085 (class 2606 OID 16671)
-- Name: dose_logs dose_logs_schedule_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.dose_logs
    ADD CONSTRAINT dose_logs_schedule_id_fkey FOREIGN KEY (schedule_id) REFERENCES public.schedules(id) ON DELETE CASCADE;


--
-- TOC entry 5079 (class 2606 OID 16587)
-- Name: medicines medicines_catalog_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.medicines
    ADD CONSTRAINT medicines_catalog_id_fkey FOREIGN KEY (catalog_id) REFERENCES public.medicine_catalog(id) ON DELETE SET NULL;


--
-- TOC entry 5080 (class 2606 OID 16582)
-- Name: medicines medicines_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.medicines
    ADD CONSTRAINT medicines_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- TOC entry 5090 (class 2606 OID 16790)
-- Name: notifications notifications_patient_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_patient_id_fkey FOREIGN KEY (patient_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- TOC entry 5091 (class 2606 OID 16759)
-- Name: notifications notifications_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- TOC entry 5088 (class 2606 OID 16716)
-- Name: refresh_tokens refresh_tokens_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.refresh_tokens
    ADD CONSTRAINT refresh_tokens_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- TOC entry 5083 (class 2606 OID 16642)
-- Name: schedules schedules_medicine_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedules
    ADD CONSTRAINT schedules_medicine_id_fkey FOREIGN KEY (medicine_id) REFERENCES public.medicines(id) ON DELETE CASCADE;


--
-- TOC entry 5084 (class 2606 OID 16647)
-- Name: schedules schedules_slot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.schedules
    ADD CONSTRAINT schedules_slot_id_fkey FOREIGN KEY (slot_id) REFERENCES public.slots(id) ON DELETE CASCADE;


--
-- TOC entry 5081 (class 2606 OID 16608)
-- Name: slots slots_device_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.slots
    ADD CONSTRAINT slots_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.devices(id) ON DELETE CASCADE;


--
-- TOC entry 5082 (class 2606 OID 16613)
-- Name: slots slots_medicine_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.slots
    ADD CONSTRAINT slots_medicine_id_fkey FOREIGN KEY (medicine_id) REFERENCES public.medicines(id) ON DELETE SET NULL;


--
-- TOC entry 5089 (class 2606 OID 16740)
-- Name: user_settings user_settings_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: postgres
--

ALTER TABLE ONLY public.user_settings
    ADD CONSTRAINT user_settings_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


-- Completed on 2026-11-22 13:43:52

--
-- PostgreSQL database dump complete
--

\unrestrict 2tozvUSSLuWbO0rO1f7aGAWZa35hN9ceiONxhj9Ppep8nIfIYMA6go6otyOhHvu

