import axios from "axios";

const publicClient = axios.create({ baseURL: "/api/v1", withCredentials: false });

export default publicClient;
